import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import load_config
from app.db import usage_daily, virtual_keys
from app.errors import BudgetExceededError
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

DEMO = "prism-sk-test-budget-demo"
BODY = {"model": "fast", "messages": [{"role": "user", "content": "hi"}]}


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(get_settings().redis_url.rsplit("/", 1)[0] + "/15")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest.fixture
def tracker(redis: Redis, engine: AsyncEngine) -> BudgetTracker:
    return BudgetTracker(redis, engine)


async def test_first_call_passes_second_is_402(
    engine: AsyncEngine, redis: Redis, tracker: BudgetTracker
) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE virtual_keys"))
        await conn.execute(
            virtual_keys.insert().values(
                id=new_id(),
                key_hash=hash_key(DEMO),
                key_prefix=DEMO[:12],
                team="t",
                monthly_budget_usd=Decimal("0.0001"),
                rpm=60,
                allowlist=["fast"],
                cache_enabled=False,
                status="active",
            )
        )
    alpha = FakeAdapter("alpha")
    alpha.queue(FakeAdapter.ok(prompt=1000, completion=500))  # costs 0.00045 > budget
    prices = load_prices(PRICES)
    cfg = load_config(DATA / "gateway.json", prices)
    app = create_app()
    app.state.pipeline = Pipeline(cfg, prices, {"alpha": alpha}, tracker)
    app.state.auth = Authenticator(engine, redis)
    app.state.limiter = RateLimiter(redis)
    app.state.usage = UsageWriter(engine)  # not started: events just queue
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://t",
        headers={"Authorization": f"Bearer {DEMO}"},
    ) as c:
        first = await c.post("/v1/chat/completions", json=BODY)
        second = await c.post("/v1/chat/completions", json=BODY)
    assert first.status_code == 200
    assert second.status_code == 402
    assert second.json()["error"]["code"] == "budget_exceeded"
    assert len(alpha.calls) == 1  # rejected before the provider


async def test_concurrent_settles_sum_exactly(tracker: BudgetTracker, redis: Redis) -> None:
    key_id, now = new_id(), datetime(2026, 12, 9, tzinfo=UTC)
    cost = Decimal("0.000000007")
    await asyncio.gather(*(tracker.settle(key_id, cost, now) for _ in range(100)))
    assert int(await redis.get(tracker.counter_key(key_id, now))) == 700
    await tracker.check(key_id, Decimal("0.000001"), now)  # 700 < 1000 nano
    with pytest.raises(BudgetExceededError):
        await tracker.check(key_id, Decimal("0.0000007"), now)  # spent == budget → deny


async def test_month_rollover_uses_new_counter(tracker: BudgetTracker) -> None:
    key_id = new_id()
    dec, jan = datetime(2026, 12, 31, 23, 59, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)
    assert tracker.counter_key(key_id, dec).endswith(":2026-12")
    assert tracker.counter_key(key_id, jan).endswith(":2027-01")
    await tracker.settle(key_id, Decimal(1), dec)
    with pytest.raises(BudgetExceededError):
        await tracker.check(key_id, Decimal(1), dec)
    await tracker.check(key_id, Decimal(1), jan)  # new month starts at zero


async def test_counter_seeded_from_usage_daily(
    tracker: BudgetTracker, engine: AsyncEngine, redis: Redis
) -> None:
    key_id, now = new_id(), datetime(2026, 12, 9, tzinfo=UTC)
    rows = [
        (date(2026, 12, 1), Decimal("0.25")),
        (date(2026, 12, 8), Decimal("0.5")),
        (date(2026, 11, 30), Decimal(9)),  # other month, ignored
    ]
    async with engine.begin() as conn:
        for day, cost in rows:
            await conn.execute(
                usage_daily.insert().values(key_id=key_id, day=day, model="-", cost_usd=cost)
            )
    with pytest.raises(BudgetExceededError):
        await tracker.check(key_id, Decimal("0.75"), now)
    assert int(await redis.get(tracker.counter_key(key_id, now))) == 750_000_000
    await tracker.check(key_id, Decimal("0.750000001"), now)
