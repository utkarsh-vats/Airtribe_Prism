import hashlib
from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import model_prices, virtual_keys
from app.seed import seed

DAY = date(2026, 12, 1)


async def _counts(engine: AsyncEngine) -> tuple[int, int]:
    async with engine.connect() as conn:
        keys = await conn.scalar(select(func.count()).select_from(virtual_keys))
        prices = await conn.scalar(select(func.count()).select_from(model_prices))
    return keys or 0, prices or 0


async def test_seed_is_idempotent(engine: AsyncEngine) -> None:
    await seed(engine, today=DAY)
    first = await _counts(engine)
    await seed(engine, today=DAY)
    assert await _counts(engine) == first == (5, 5)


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
