from collections.abc import AsyncIterator
from decimal import Decimal

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import load_config
from app.db import virtual_keys
from app.gateway.auth import Authenticator, hash_key
from app.gateway.budget import BudgetTracker
from app.gateway.pipeline import Pipeline
from app.gateway.ratelimit import RateLimiter
from app.ids import new_id
from app.main import create_app
from app.metering.pricing import load_prices
from app.metering.usage_writer import UsageWriter
from app.providers.base import ChatChunk
from app.providers.fake import FakeAdapter
from app.settings import get_settings
from tests.test_config import DATA, PRICES

KEY = "prism-sk-test-reasoning"
ADJUSTED = "x-prism-max-tokens-adjusted"


def body(model: str = "athena", **extra: object) -> dict:
    return {"model": model, "messages": [{"role": "user", "content": "hi"}], **extra}


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(get_settings().redis_url.rsplit("/", 1)[0] + "/15")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest.fixture
async def client(engine: AsyncEngine, redis: Redis) -> AsyncIterator[httpx.AsyncClient]:
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE virtual_keys"))
        await conn.execute(
            virtual_keys.insert().values(
                id=new_id(),
                key_hash=hash_key(KEY),
                key_prefix=KEY[:12],
                team="reasoning",
                monthly_budget_usd=Decimal(5),
                rpm=600,
                allowlist=["fast", "athena"],
                cache_enabled=False,
                status="active",
            )
        )
    alpha = FakeAdapter("alpha")
    openrouter = FakeAdapter("openrouter")
    prices = load_prices(PRICES)
    cfg = load_config(DATA / "gateway.json", prices)
    app = create_app()
    app.state.pipeline = Pipeline(
        cfg, prices, {"alpha": alpha, "openrouter": openrouter}, BudgetTracker(redis, engine)
    )
    app.state.auth = Authenticator(engine, redis)
    app.state.limiter = RateLimiter(redis)
    app.state.usage = UsageWriter(engine)
    app.state.fakes = (alpha, openrouter)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://t",
        headers={"Authorization": f"Bearer {KEY}"},
    ) as c:
        yield c


def upstream(client: httpx.AsyncClient) -> FakeAdapter:
    return client._transport.app.state.fakes[1]  # type: ignore[attr-defined]


async def test_default_effort_injected_when_client_sends_none(client: httpx.AsyncClient) -> None:
    r = await client.post("/v1/chat/completions", json=body())
    assert r.status_code == 200
    call = upstream(client).calls[0]
    assert call.reasoning == {"max_tokens": 384}  # athena's budget_tokens
    assert "reasoning_effort" not in call.extra and "reasoning" not in call.extra


@pytest.mark.parametrize(
    "extra",
    [
        {"reasoning_effort": "high"},
        {"reasoning": {"effort": "medium"}},
        {"reasoning": {"max_tokens": 200}},
    ],
)
async def test_client_value_wins(client: httpx.AsyncClient, extra: dict) -> None:
    r = await client.post("/v1/chat/completions", json=body(**extra))
    assert r.status_code == 200
    call = upstream(client).calls[0]
    expected = extra.get("reasoning") or {"effort": extra["reasoning_effort"]}
    assert call.reasoning == expected  # the client's value, not the alias default
    assert "reasoning" not in call.extra and "reasoning_effort" not in call.extra


@pytest.mark.parametrize(
    "extra",
    [
        {"reasoning_effort": "extreme"},
        {"reasoning_effort": 3},
        {"reasoning_effort": []},
        {"reasoning": {"effort": {}}},
        {"reasoning": "high"},
        {"reasoning": {"effort": "max"}},
        {"reasoning": {"max_tokens": 0}},
        {"reasoning": {"max_tokens": True}},
        {"reasoning": {"effort": "low", "max_tokens": 100}},
    ],
)
async def test_bad_reasoning_value_is_400(client: httpx.AsyncClient, extra: dict) -> None:
    r = await client.post("/v1/chat/completions", json=body(**extra))
    assert r.status_code == 400 and r.json()["error"]["type"] == "invalid_request_error"
    assert upstream(client).calls == []


async def test_max_tokens_floor_raises_and_sets_header(client: httpx.AsyncClient) -> None:
    r = await client.post("/v1/chat/completions", json=body(max_tokens=512))
    assert r.headers[ADJUSTED] == "1408"  # budget 384 + 1024 visible
    assert upstream(client).calls[0].extra["max_tokens"] == 1408  # what upstream actually gets


async def test_max_completion_tokens_is_raised_too(client: httpx.AsyncClient) -> None:
    r = await client.post("/v1/chat/completions", json=body(max_completion_tokens=10))
    assert r.headers[ADJUSTED] == "1408"
    assert upstream(client).calls[0].extra["max_completion_tokens"] == 1408


@pytest.mark.parametrize("extra", [{"max_tokens": 1408}, {"max_tokens": 2000}, {}])
async def test_no_header_when_not_adjusted(client: httpx.AsyncClient, extra: dict) -> None:
    r = await client.post("/v1/chat/completions", json=body(**extra))
    assert ADJUSTED not in r.headers
    assert upstream(client).calls[0].extra["max_tokens"] == extra.get("max_tokens", 2048)


async def test_ceiling_still_applies(client: httpx.AsyncClient) -> None:
    r = await client.post("/v1/chat/completions", json=body(max_tokens=2049))
    assert r.status_code == 400


def test_floor_is_capped_by_the_ceiling() -> None:
    pipe = Pipeline.__new__(Pipeline)
    pipe.cfg = load_config(DATA / "gateway.json", load_prices(PRICES))
    assert pipe._floor("athena", 512) == 512  # floor 1408 > ceiling 512
    assert pipe._floor("athena", 4096) == 1408  # budget 384 + min_output 1024
    assert pipe._floor("fast", 4096) is None


async def test_streams_get_the_header_and_default_too(client: httpx.AsyncClient) -> None:
    upstream(client).set_stream([ChatChunk({"choices": [{"delta": {"content": "a"}}]})])
    r = await client.post("/v1/chat/completions", json=body(max_tokens=100, stream=True))
    assert r.status_code == 200 and r.headers[ADJUSTED] == "1408"
    call = upstream(client).calls[0]
    assert call.reasoning == {"max_tokens": 384} and call.extra["max_tokens"] == 1408


async def test_non_reasoning_alias_is_untouched(client: httpx.AsyncClient) -> None:
    alpha = client._transport.app.state.fakes[0]  # type: ignore[attr-defined]
    r = await client.post(
        "/v1/chat/completions",
        json=body("fast", max_tokens=5, reasoning_effort="bogus", reasoning="x"),
    )
    assert r.status_code == 200 and ADJUSTED not in r.headers
    call = alpha.calls[0]
    assert call.reasoning is None
    assert call.extra == {"max_tokens": 5, "reasoning_effort": "bogus", "reasoning": "x"}


async def test_null_client_values_are_dropped_and_default_applies(
    client: httpx.AsyncClient,
) -> None:
    await client.post("/v1/chat/completions", json=body(reasoning_effort=None, reasoning=None))
    call = upstream(client).calls[0]
    assert call.reasoning == {"max_tokens": 384}
    assert "reasoning_effort" not in call.extra and "reasoning" not in call.extra


def test_effort_and_budget_together_is_a_config_error(tmp_path) -> None:
    import json

    from app.config import ConfigError

    cfg = json.loads((DATA / "gateway.json").read_text())
    cfg["model_aliases"]["athena"]["reasoning"]["effort"] = "low"
    path = tmp_path / "gateway.json"
    path.write_text(json.dumps(cfg))
    with pytest.raises(ConfigError, match="mutually exclusive"):
        load_config(path, load_prices(PRICES))


def test_floor_maths() -> None:
    from app.config import ReasoningConfig

    def floor(**kw: int) -> int | None:
        pipe = Pipeline.__new__(Pipeline)
        cfg = load_config(DATA / "gateway.json", load_prices(PRICES))
        alias = cfg.model_aliases["athena"].model_copy(update={"reasoning": ReasoningConfig(**kw)})
        pipe.cfg = cfg.model_copy(update={"model_aliases": {**cfg.model_aliases, "athena": alias}})
        return pipe._floor("athena", 2048)

    assert floor(budget_tokens=384, min_output_tokens=1024) == 1408
    assert floor(min_output_tokens=1024) == 1024
    assert floor(budget_tokens=2000, min_output_tokens=1024) == 2048  # capped by the ceiling
    assert floor(effort="low") is None


async def test_client_reasoning_travels_to_the_failover_target(client: httpx.AsyncClient) -> None:
    from app.providers.base import ErrorKind, ProviderError

    alpha = client._transport.app.state.fakes[0]  # type: ignore[attr-defined]
    upstream(client).queue(ProviderError(ErrorKind.DOWN, 503, "down"))
    r = await client.post("/v1/chat/completions", json=body(reasoning={"max_tokens": 200}))
    assert r.status_code == 200 and r.headers["x-prism-provider"] == "alpha"
    assert upstream(client).calls[0].reasoning == alpha.calls[0].reasoning == {"max_tokens": 200}
    assert "reasoning" not in alpha.calls[0].extra  # the adapter, not passthrough, decides


async def test_client_budget_at_or_above_the_ceiling_is_400(client: httpx.AsyncClient) -> None:
    for budget in (2048, 5000):
        r = await client.post("/v1/chat/completions", json=body(reasoning={"max_tokens": budget}))
        assert r.status_code == 400
    assert upstream(client).calls == []
    r = await client.post("/v1/chat/completions", json=body(reasoning={"max_tokens": 1.5}))
    assert r.status_code == 400


async def test_client_reasoning_is_normalised(client: httpx.AsyncClient) -> None:
    await client.post(
        "/v1/chat/completions",
        json=body(reasoning={"effort": None, "max_tokens": None, "junk": 1, "exclude": True}),
    )
    await client.post("/v1/chat/completions", json=body(reasoning={}))
    first, second = upstream(client).calls
    assert first.reasoning == {"exclude": True}  # nulls and unknown keys dropped
    assert second.reasoning == {"max_tokens": 384}  # empty means absent: alias default
