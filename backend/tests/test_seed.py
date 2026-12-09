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
    assert await _counts(engine) == first == (5, 6)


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
