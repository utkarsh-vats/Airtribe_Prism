import asyncio
import math
import time
from collections.abc import Callable, Iterable
from typing import Any
from uuid import uuid4

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import DegradationConfig

log = structlog.get_logger()
RECORD_TIMEOUT_S = 0.1


class ProviderHealth:
    """Per-provider attempt outcomes and latencies over a sliding window, kept in Redis.

    Display-only: nothing on the request path reads it, and recording never fails a request.
    """

    def __init__(
        self, redis: Redis, cfg: DegradationConfig, now_ms: Callable[[], int] | None = None
    ) -> None:
        self._redis = redis
        self._cfg = cfg
        self._now_ms = now_ms or (lambda: int(time.time() * 1000))

    @staticmethod
    def _key(provider: str) -> str:
        return f"ph:{provider}"

    async def record(self, provider: str, ok: bool, latency_ms: int) -> None:
        now = self._now_ms()
        key = self._key(provider)
        try:
            async with asyncio.timeout(RECORD_TIMEOUT_S):  # a slow Redis must not slow requests
                async with self._redis.pipeline(transaction=False) as pipe:
                    pipe.zadd(key, {f"{uuid4().hex}:{int(ok)}:{latency_ms}": now})
                    pipe.zremrangebyscore(key, "-inf", now - self._cfg.window_s * 1000)
                    pipe.expire(key, self._cfg.window_s * 2)
                    await pipe.execute()
        except Exception:  # noqa: BLE001  display-only: never fail or delay the request path
            log.warning("provider_health_record_failed")

    async def snapshot(self, providers: Iterable[str]) -> list[dict[str, Any]]:
        now = self._now_ms()
        out: list[dict[str, Any]] = []
        for name in providers:
            try:
                members = await self._redis.zrangebyscore(
                    self._key(name), now - self._cfg.window_s * 1000, "+inf"
                )
            except RedisError:
                log.warning("provider_health_read_failed")
                members = []
            samples = [str(m.decode() if isinstance(m, bytes) else m).split(":") for m in members]
            failures = sum(1 for s in samples if s[1] != "1")
            lats = sorted(int(s[2]) for s in samples)
            attempts = len(samples)
            error_rate = failures / attempts if attempts else 0.0
            p95 = lats[math.ceil(0.95 * attempts) - 1] if attempts else None
            degraded = attempts > 0 and (
                error_rate >= self._cfg.error_rate or (p95 is not None and p95 > self._cfg.p95_ms)
            )
            out.append(
                {
                    "provider": name,
                    "attempts": attempts,
                    "error_rate": round(error_rate, 3),
                    "p95_ms": p95,
                    "status": "degraded" if degraded else "healthy",
                }
            )
        return out
