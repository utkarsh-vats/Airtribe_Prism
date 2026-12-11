from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import usage_daily
from app.errors import BudgetExceededError, ServiceUnavailableError
from app.money import round_usd, to_nano

log = structlog.get_logger()

TTL_S = 40 * 24 * 3600


def _month_bounds(now: datetime) -> tuple[date, date]:
    first = date(now.year, now.month, 1)
    nxt = date(now.year + (now.month == 12), now.month % 12 + 1, 1)
    return first, nxt


class BudgetTracker:
    """Monthly spend counter per key in Redis (integer nano-USD), seeded from usage_daily."""

    def __init__(self, redis: Redis, engine: AsyncEngine) -> None:
        self._redis = redis
        self._engine = engine

    @staticmethod
    def counter_key(key_id: UUID, now: datetime) -> str:
        return f"budget:{key_id}:{now.astimezone(UTC):%Y-%m}"

    async def _spent_nano(self, key_id: UUID, now: datetime) -> int:
        name = self.counter_key(key_id, now)
        raw = await self._redis.get(name)
        if raw is not None:
            return int(raw)
        first, nxt = _month_bounds(now.astimezone(UTC))
        async with self._engine.connect() as conn:
            total = (
                await conn.execute(
                    select(func.coalesce(func.sum(usage_daily.c.cost_usd), 0)).where(
                        usage_daily.c.key_id == key_id,
                        usage_daily.c.day >= first,
                        usage_daily.c.day < nxt,
                    )
                )
            ).scalar_one()
        seed = to_nano(round_usd(Decimal(total)))
        await self._redis.set(name, seed, nx=True, ex=TTL_S)
        return int(await self._redis.get(name) or seed)

    async def spent(self, key_id: UUID, now: datetime | None = None) -> Decimal:
        """Month-to-date spend in USD (for the admin API)."""
        try:
            return Decimal(await self._spent_nano(key_id, now or datetime.now(UTC))).scaleb(-9)
        except RedisError:
            raise ServiceUnavailableError("Budget store unavailable") from None

    async def check(
        self, key_id: UUID, monthly_budget_usd: Decimal, now: datetime | None = None
    ) -> None:
        """Admit iff spent < budget (DESIGN §7). Fails closed when Redis is unavailable."""
        now = now or datetime.now(UTC)
        try:
            spent = await self._spent_nano(key_id, now)
        except RedisError:
            raise ServiceUnavailableError("Budget store unavailable") from None
        if spent >= to_nano(round_usd(monthly_budget_usd)):
            raise BudgetExceededError("Monthly budget exceeded for this key")

    async def settle(self, key_id: UUID, cost: Decimal, now: datetime | None = None) -> None:
        """Add the (already rounded) cost to the counter. Never raises: the response is served."""
        if not cost:
            return
        now = now or datetime.now(UTC)
        try:
            await self._spent_nano(key_id, now)  # make sure the counter is seeded first
            await self._redis.incrby(self.counter_key(key_id, now), to_nano(cost))
        except RedisError:
            log.error("budget_settle_failed", key_id=str(key_id))
