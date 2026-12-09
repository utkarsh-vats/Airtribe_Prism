import asyncio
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
from app.providers.fake import FakeAdapter
from app.settings import get_settings
from tests.test_config import DATA, PRICES

BODY = {"model": "fast", "messages": [{"role": "user", "content": "hi"}]}
GOOD, NARROW, TINY, BAD = "sk-u-good", "sk-u-narrow", "sk-u-tiny", "sk-u-unknown"
COST = Decimal("0.000495")  # 1000 in / 500 out on alpha-small, billed (0.00045 + 10%)


def _row(raw: str, allowlist: list[str], rpm: int = 60, budget: str = "5") -> dict:
    return {
        "id": new_id(),
        "key_hash": hash_key(raw),
        "key_prefix": raw[:12],
        "team": "t",
        "monthly_budget_usd": Decimal(budget),
        "rpm": rpm,
        "allowlist": allowlist,
        "cache_enabled": False,
        "status": "active",
    }


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(get_settings().redis_url.rsplit("/", 1)[0] + "/15")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest.fixture
async def env(
    engine: AsyncEngine, redis: Redis
) -> AsyncIterator[tuple[httpx.AsyncClient, UsageWriter]]:
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE virtual_keys, request_logs, usage_daily"))
        await conn.execute(
            virtual_keys.insert(),
            [
                _row(GOOD, ["fast"], rpm=3),
                _row(NARROW, ["fast"]),
                _row(TINY, ["fast"], budget="0.0001"),
            ],
        )
    alpha = FakeAdapter("alpha")
    for _ in range(4):
        alpha.queue(FakeAdapter.ok(prompt=1000, completion=500))
    prices = load_prices(PRICES)
    cfg = load_config(DATA / "gateway.json", prices)
    app = create_app()
    app.state.pipeline = Pipeline(cfg, prices, {"alpha": alpha}, BudgetTracker(redis, engine))
    app.state.auth = Authenticator(engine, redis)
    app.state.limiter = RateLimiter(redis)
    writer = app.state.usage = UsageWriter(engine, interval_s=60)  # only shutdown flushes
    writer.start()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c, writer


def _post(c: httpx.AsyncClient, key: str, body: dict = BODY) -> asyncio.Future[httpx.Response]:
    return c.post("/v1/chat/completions", json=body, headers={"Authorization": f"Bearer {key}"})


async def test_mixed_burst_logs_every_request_and_reconciles(
    env: tuple[httpx.AsyncClient, UsageWriter], engine: AsyncEngine
) -> None:
    c, writer = env
    codes = [(await _post(c, GOOD)).status_code for _ in range(4)]  # 3 ok, then 429
    assert codes == [200, 200, 200, 429]
    assert (await _post(c, BAD)).status_code == 401
    assert (await _post(c, NARROW, {**BODY, "model": "smart"})).status_code == 403
    assert (await _post(c, TINY)).status_code == 200
    over = await _post(c, TINY)
    assert over.status_code == 402
    bad_body = await _post(c, GOOD, {"model": "fast", "messages": []})
    assert bad_body.status_code == 400

    await writer.stop()  # shutdown flush: nothing was flushed before this (interval 60 s)

    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT * FROM request_logs"))).mappings().all()
        daily = (await conn.execute(text("SELECT * FROM usage_daily"))).mappings().all()
        ids = {
            r["key_hash"]: r["id"]
            for r in (await conn.execute(text("SELECT id, key_hash FROM virtual_keys"))).mappings()
        }
    assert len(rows) == 9
    by_status: dict[str, int] = {}
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    assert by_status == {
        "ok": 4,
        "rejected_rate_limit": 1,
        "rejected_auth": 1,
        "rejected_allowlist": 1,
        "rejected_budget": 1,
        "rejected_invalid": 1,
    }
    auth = next(r for r in rows if r["status"] == "rejected_auth")
    assert auth["key_id"] is None and auth["key_fingerprint"] == hash_key(BAD)[:12]
    assert all(BAD not in str(dict(r)) for r in rows)
    assert (
        str(next(r for r in rows if r["status"] == "rejected_budget")["id"])
        == over.headers["x-prism-request-id"]
    )

    good = [d for d in daily if d["key_id"] == ids[hash_key(GOOD)]]
    served = next(d for d in good if d["model"] != "-")
    assert (served["requests"], served["prompt_tokens"], served["completion_tokens"]) == (
        3,
        3000,
        1500,
    )
    assert served["cost_usd"] == 3 * COST
    assert sum(d["rejections"] for d in good) == 2  # 429 + invalid body
    tiny = next(d for d in daily if d["key_id"] == ids[hash_key(TINY)] and d["model"] != "-")
    assert tiny["requests"] == 1 and tiny["cost_usd"] == COST
    # Every key-bound row is accounted for: requests + rejections == rows with a key_id.
    assert sum(d["requests"] + d["rejections"] for d in daily) == sum(
        r["key_id"] is not None for r in rows
    )
