import asyncio
from collections.abc import AsyncIterator

import pytest
from redis.asyncio import Redis

from app.errors import RateLimitError, ServiceUnavailableError
from app.gateway.ratelimit import RateLimiter
from app.ids import new_id
from app.settings import get_settings


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(get_settings().redis_url.rsplit("/", 1)[0] + "/15")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


async def _try(limiter: RateLimiter, key_id, rpm: int, now_ms: int | None = None) -> bool:
    try:
        await limiter.check(key_id, rpm, now_ms)
    except RateLimitError:
        return False
    return True


async def test_concurrent_calls_admit_exactly_rpm(redis: Redis) -> None:
    limiter, key_id = RateLimiter(redis), new_id()
    results = await asyncio.gather(*(_try(limiter, key_id, 10) for _ in range(50)))
    assert sum(results) == 10


async def test_rejected_calls_add_no_entries(redis: Redis) -> None:
    limiter, key_id = RateLimiter(redis), new_id()
    for _ in range(25):
        await _try(limiter, key_id, 5)
    assert await redis.zcard(f"rl:{key_id}") == 5


async def test_window_slides(redis: Redis) -> None:
    limiter, key_id = RateLimiter(redis), new_id()
    t0 = 1_000_000
    assert await _try(limiter, key_id, 2, t0)
    assert await _try(limiter, key_id, 2, t0 + 10_000)
    assert not await _try(limiter, key_id, 2, t0 + 30_000)
    assert await _try(limiter, key_id, 2, t0 + 60_001)  # first entry expired
    assert not await _try(limiter, key_id, 2, t0 + 60_002)  # second still inside the window


async def test_retry_after_header(redis: Redis) -> None:
    limiter, key_id = RateLimiter(redis), new_id()
    await limiter.check(key_id, 1, 1_000_000)
    with pytest.raises(RateLimitError) as exc:
        await limiter.check(key_id, 1, 1_020_000)
    assert exc.value.headers["Retry-After"] == "40"


async def test_redis_down_fails_closed() -> None:
    dead = Redis.from_url("redis://127.0.0.1:1/0")
    with pytest.raises(ServiceUnavailableError):
        await RateLimiter(dead).check(new_id(), 10)
    await dead.aclose()
