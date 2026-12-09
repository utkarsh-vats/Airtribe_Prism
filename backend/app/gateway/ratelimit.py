import math
from pathlib import Path
from uuid import UUID, uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.errors import RateLimitError, ServiceUnavailableError

WINDOW_MS = 60_000
_SCRIPT = (Path(__file__).with_name("ratelimit.lua")).read_text()


class RateLimiter:
    """Per-key requests-per-minute limit. Fails closed (503) when Redis is unavailable."""

    def __init__(self, redis: Redis, window_ms: int = WINDOW_MS) -> None:
        self._redis = redis
        self._window_ms = window_ms
        self._script = redis.register_script(_SCRIPT)  # EVALSHA, falls back to EVAL on NOSCRIPT

    async def check(self, key_id: UUID, rpm: int, now_ms: int | None = None) -> None:
        try:
            allowed, retry_ms = await self._script(
                keys=[f"rl:{key_id}"],
                args=[rpm, self._window_ms, uuid4().hex, "" if now_ms is None else now_ms],
            )
        except RedisError:
            raise ServiceUnavailableError("Rate limiter unavailable") from None
        if not allowed:
            retry_s = max(1, math.ceil(int(retry_ms) / 1000))
            raise RateLimitError(
                "Rate limit exceeded for this key", headers={"Retry-After": str(retry_s)}
            )
