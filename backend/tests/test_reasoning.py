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
    assert call.reasoning_effort == "low"
    assert "reasoning_effort" not in call.extra and "reasoning" not in call.extra


@pytest.mark.parametrize(
    "extra", [{"reasoning_effort": "high"}, {"reasoning": {"effort": "medium"}}]
)
async def test_client_value_wins(client: httpx.AsyncClient, extra: dict) -> None:
    r = await client.post("/v1/chat/completions", json=body(**extra))
    assert r.status_code == 200
    call = upstream(client).calls[0]
    assert call.reasoning_effort is None  # no alias default on top
    assert {k: call.extra[k] for k in extra} == extra  # passed through as sent


@pytest.mark.parametrize(
    "extra",
    [
        {"reasoning_effort": "extreme"},
        {"reasoning_effort": 3},
        {"reasoning_effort": []},
        {"reasoning": {"effort": {}}},
        {"reasoning": "high"},
        {"reasoning": {"effort": "max"}},
    ],
)
async def test_bad_reasoning_value_is_400(client: httpx.AsyncClient, extra: dict) -> None:
    r = await client.post("/v1/chat/completions", json=body(**extra))
    assert r.status_code == 400 and r.json()["error"]["type"] == "invalid_request_error"
    assert upstream(client).calls == []


async def test_max_tokens_floor_raises_and_sets_header(client: httpx.AsyncClient) -> None:
    r = await client.post("/v1/chat/completions", json=body(max_tokens=512))
    assert r.headers[ADJUSTED] == "1024"
    assert upstream(client).calls[0].extra["max_tokens"] == 1024  # what upstream actually gets


async def test_max_completion_tokens_is_raised_too(client: httpx.AsyncClient) -> None:
    r = await client.post("/v1/chat/completions", json=body(max_completion_tokens=10))
    assert r.headers[ADJUSTED] == "1024"
    assert upstream(client).calls[0].extra["max_completion_tokens"] == 1024


@pytest.mark.parametrize("extra", [{"max_tokens": 1024}, {"max_tokens": 2000}, {}])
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
    assert pipe._floor("athena", 512) == 512  # floor 1024 > ceiling 512
    assert pipe._floor("athena", 4096) == 1024
    assert pipe._floor("fast", 4096) is None


async def test_streams_get_the_header_and_default_too(client: httpx.AsyncClient) -> None:
    upstream(client).set_stream([ChatChunk({"choices": [{"delta": {"content": "a"}}]})])
    r = await client.post("/v1/chat/completions", json=body(max_tokens=100, stream=True))
    assert r.status_code == 200 and r.headers[ADJUSTED] == "1024"
    call = upstream(client).calls[0]
    assert call.reasoning_effort == "low" and call.extra["max_tokens"] == 1024


async def test_non_reasoning_alias_is_untouched(client: httpx.AsyncClient) -> None:
    alpha = client._transport.app.state.fakes[0]  # type: ignore[attr-defined]
    r = await client.post(
        "/v1/chat/completions",
        json=body("fast", max_tokens=5, reasoning_effort="bogus", reasoning="x"),
    )
    assert r.status_code == 200 and ADJUSTED not in r.headers
    call = alpha.calls[0]
    assert call.reasoning_effort is None
    assert call.extra == {"max_tokens": 5, "reasoning_effort": "bogus", "reasoning": "x"}
