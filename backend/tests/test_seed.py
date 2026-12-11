import hashlib
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import ConfigError
from app.db import model_prices, virtual_keys
from app.seed import seed, validate_allowlists

DAY = date(2026, 12, 1)


async def _counts(engine: AsyncEngine) -> tuple[int, int]:
    async with engine.connect() as conn:
        keys = await conn.scalar(select(func.count()).select_from(virtual_keys))
        prices = await conn.scalar(select(func.count()).select_from(model_prices))
    return keys or 0, prices or 0


@pytest.fixture(autouse=True)
async def _clean_tables(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE virtual_keys, model_prices"))


async def test_seed_does_not_overwrite_edits(engine: AsyncEngine) -> None:
    await seed(engine, today=DAY)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE virtual_keys SET status = 'disabled'"))
    await seed(engine, today=DAY)
    async with engine.connect() as conn:
        statuses = set((await conn.execute(select(virtual_keys.c.status))).scalars())
    assert statuses == {"disabled"}


def test_unknown_allowlist_alias_fails() -> None:
    with pytest.raises(ConfigError, match="unknown aliases"):
        validate_allowlists([{"team": "t", "allowlist": ["fast", "typo"]}], {"fast"})


async def test_seed_is_idempotent(engine: AsyncEngine) -> None:
    await seed(engine, today=DAY)
    first = await _counts(engine)
    await seed(engine, today=DAY)
    assert await _counts(engine) == first == (5, 11)


async def test_seed_stores_hash_prefix_and_exact_money(engine: AsyncEngine) -> None:
    await seed(engine, today=DAY)
    raw = "prism-sk-budget-demo-0j1k2l"
    async with engine.connect() as conn:
        row = (
            await conn.execute(select(virtual_keys).where(virtual_keys.c.team == "budget-demo"))
        ).one()
    assert row.key_hash == hashlib.sha256(raw.encode()).hexdigest()
    assert row.key_prefix == raw[:12]
    assert row.monthly_budget_usd == Decimal("0.000010000")
    assert raw not in repr(tuple(row))


async def test_set_allowlist_changes_only_that_team(engine: AsyncEngine) -> None:
    from app.cli import set_allowlist

    await seed(engine, today=DAY)

    async def allow(team: str) -> list[str]:
        async with engine.connect() as conn:
            return list(
                (
                    await conn.execute(
                        select(virtual_keys.c.allowlist).where(virtual_keys.c.team == team)
                    )
                ).scalar_one()
            )

    before = await allow("search")
    assert await set_allowlist(engine, "playground", ["fast", "hermes", "argus"]) == 1
    assert await allow("playground") == ["fast", "hermes", "argus"]
    assert await allow("search") == before
    with pytest.raises(ConfigError, match="unknown alias"):
        await set_allowlist(engine, "playground", ["fast", "nope"])
    assert await set_allowlist(engine, "ghost-team", ["fast"]) == 0


async def test_reset_demo_clears_only_the_demo_key_this_month(engine: AsyncEngine) -> None:
    from datetime import UTC, datetime

    from redis.asyncio import Redis

    from app.cli import reset_demo
    from app.db import usage_daily
    from app.gateway.budget import BudgetTracker
    from app.settings import get_settings

    await seed(engine, today=DAY)
    now = datetime(2026, 12, 9, tzinfo=UTC)
    async with engine.begin() as conn:
        ids = dict((await conn.execute(select(virtual_keys.c.team, virtual_keys.c.id))).all())
        await conn.execute(text("TRUNCATE usage_daily"))
        for team, day in [
            ("budget-demo", date(2026, 12, 3)),
            ("budget-demo", date(2026, 11, 30)),
            ("search", date(2026, 12, 3)),
        ]:
            await conn.execute(
                usage_daily.insert().values(
                    key_id=ids[team], day=day, model="-", cost_usd=Decimal(1)
                )
            )
    redis = Redis.from_url(get_settings().redis_url.rsplit("/", 1)[0] + "/15")
    await redis.flushdb()
    try:
        await redis.set(BudgetTracker.counter_key(ids["budget-demo"], now), 123)
        assert await reset_demo(engine, redis, now) == 1  # December row only
        assert await redis.get(BudgetTracker.counter_key(ids["budget-demo"], now)) is None
    finally:
        await redis.flushdb()
        await redis.aclose()
    async with engine.connect() as conn:
        left = (await conn.execute(select(func.count()).select_from(usage_daily))).scalar_one()
    assert left == 2  # demo's November row and search's December row
