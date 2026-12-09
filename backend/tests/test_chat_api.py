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
from app.providers.base import ErrorKind, ProviderError
from app.providers.fake import FakeAdapter
from app.settings import get_settings
from tests.test_config import DATA, PRICES

BODY = {"model": "fast", "messages": [{"role": "user", "content": "hi"}]}
GOOD = "prism-sk-test-good"
OFF = "prism-sk-test-off"
NARROW = "prism-sk-test-narrow"
GHOST = "prism-sk-test-ghost"


def _row(raw: str, allowlist: list[str], status: str = "active") -> dict:
    return {
        "id": new_id(),
        "key_hash": hash_key(raw),
        "key_prefix": raw[:12],
        "team": "t",
        "monthly_budget_usd": Decimal(5),
        "rpm": 60,
        "allowlist": allowlist,
        "cache_enabled": False,
        "status": status,
    }


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    # Dedicated logical DB so the dev gateway's keys are never touched.
    r = Redis.from_url(get_settings().redis_url.rsplit("/", 1)[0] + "/15")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest.fixture
async def seeded(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE virtual_keys"))
        await conn.execute(
            virtual_keys.insert(),
            [
                _row(GOOD, ["fast", "smart", "auto"]),
                _row(OFF, ["fast"], status="disabled"),
                _row(NARROW, ["fast"]),
                _row(GHOST, ["ghost"]),  # allowlisted but not a configured alias
            ],
        )


@pytest.fixture
def alpha() -> FakeAdapter:
    return FakeAdapter("alpha")


@pytest.fixture
def beta() -> FakeAdapter:
    return FakeAdapter("beta")


@pytest.fixture
async def client(
    alpha: FakeAdapter, beta: FakeAdapter, engine: AsyncEngine, redis: Redis, seeded: None
) -> AsyncIterator[httpx.AsyncClient]:
    prices = load_prices(PRICES)
    cfg = load_config(DATA / "gateway.json", prices)
    app = create_app()
    budget = BudgetTracker(redis, engine)
    app.state.pipeline = Pipeline(cfg, prices, {"alpha": alpha, "beta": beta}, budget)
    app.state.auth = Authenticator(engine, redis)
    app.state.limiter = RateLimiter(redis)
    app.state.usage = UsageWriter(engine)  # not started: events just queue
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://t", headers={"Authorization": f"Bearer {GOOD}"}
    ) as c:
        yield c


async def test_headers_and_cost(client: httpx.AsyncClient, alpha: FakeAdapter) -> None:
    alpha.queue(FakeAdapter.ok(prompt=1000, completion=500))
    r = await client.post("/v1/chat/completions", json=BODY)
    assert r.status_code == 200
    assert r.headers["x-prism-provider"] == "alpha"
    assert r.headers["x-prism-cache"] == "miss"
    assert r.headers["x-prism-fallback"] == "false"
    assert r.headers["x-prism-cost-usd"] == "0.00045"  # alpha-small: 0.15 / 0.60 per 1M
    assert r.headers["x-prism-request-id"]
    assert alpha.calls[0].model == "alpha-small"


async def test_extra_fields_pass_through(client: httpx.AsyncClient, alpha: FakeAdapter) -> None:
    await client.post("/v1/chat/completions", json={**BODY, "temperature": 0.2, "max_tokens": 5})
    assert alpha.calls[0].extra == {"temperature": 0.2, "max_tokens": 5}


async def test_unknown_model_404(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/v1/chat/completions",
        json={**BODY, "model": "ghost"},
        headers={"Authorization": f"Bearer {GHOST}"},
    )
    assert r.status_code == 404
    assert r.json()["error"]["type"] == "not_found_error"


async def test_empty_messages_400(client: httpx.AsyncClient) -> None:
    r = await client.post("/v1/chat/completions", json={"model": "fast", "messages": []})
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "invalid_request_error"


async def test_upstream_failure_502_without_leak(
    client: httpx.AsyncClient, alpha: FakeAdapter, beta: FakeAdapter
) -> None:
    alpha.queue(ProviderError(ErrorKind.DOWN, 503, "boom"))
    beta.queue(ProviderError(ErrorKind.DOWN, 503, "boom"))
    r = await client.post("/v1/chat/completions", json=BODY)
    assert r.status_code == 502
    assert "boom" not in r.text


async def test_missing_key_401(client: httpx.AsyncClient) -> None:
    r = await client.post("/v1/chat/completions", json=BODY, headers={"Authorization": ""})
    assert r.status_code == 401
    assert r.json()["error"]["type"] == "authentication_error"


async def test_bad_key_401(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/v1/chat/completions", json=BODY, headers={"Authorization": "Bearer nope"}
    )
    assert r.status_code == 401


async def test_disabled_key_401(client: httpx.AsyncClient) -> None:
    for _ in range(2):  # second call is served from the Redis cache
        r = await client.post(
            "/v1/chat/completions", json=BODY, headers={"Authorization": f"Bearer {OFF}"}
        )
        assert r.status_code == 401


async def test_allowlist_deny_403(client: httpx.AsyncClient, alpha: FakeAdapter) -> None:
    r = await client.post(
        "/v1/chat/completions",
        json={**BODY, "model": "smart"},
        headers={"Authorization": f"Bearer {NARROW}"},
    )
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "model_not_allowed"
    assert alpha.calls == []


async def test_auto_checked_as_sent(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/v1/chat/completions",
        json={**BODY, "model": "auto"},
        headers={"Authorization": f"Bearer {NARROW}"},
    )
    assert r.status_code == 403


async def test_key_cached_in_redis(client: httpx.AsyncClient, redis: Redis) -> None:
    assert (await client.post("/v1/chat/completions", json=BODY)).status_code == 200
    ttl = await redis.ttl(f"vk:{hash_key(GOOD)}")
    assert 0 < ttl <= 30


async def test_models_list(client: httpx.AsyncClient) -> None:
    r = await client.get("/v1/models", headers={"Authorization": f"Bearer {NARROW}"})
    assert r.status_code == 200
    assert [m["id"] for m in r.json()["data"]] == ["fast"]
    assert r.json()["object"] == "list"
    assert (
        await client.get("/v1/models", headers={"Authorization": "Bearer x"})
    ).status_code == 401


async def test_upstream_client_error_400_sanitised(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    alpha.queue(ProviderError(ErrorKind.CLIENT, 400, "bad"))
    r = await client.post("/v1/chat/completions", json=BODY)
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "invalid_request_error"
