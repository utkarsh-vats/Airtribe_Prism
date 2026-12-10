import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import virtual_keys
from app.errors import AuthenticationError, ModelNotAllowedError

log = structlog.get_logger()

CACHE_TTL_S = 30


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def parse_bearer(header: str | None) -> str | None:
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token


@dataclass(frozen=True)
class VirtualKey:
    id: UUID
    team: str
    monthly_budget_usd: Decimal
    rpm: int
    tpm: int | None
    allowlist: tuple[str, ...]
    cache_enabled: bool
    cache_threshold: Decimal | None
    status: str

    def to_json(self) -> str:
        return json.dumps(
            {
                "id": str(self.id),
                "team": self.team,
                "monthly_budget_usd": str(self.monthly_budget_usd),
                "rpm": self.rpm,
                "tpm": self.tpm,
                "allowlist": list(self.allowlist),
                "cache_enabled": self.cache_enabled,
                "cache_threshold": None
                if self.cache_threshold is None
                else str(self.cache_threshold),
                "status": self.status,
            }
        )

    @classmethod
    def from_json(cls, raw: str) -> VirtualKey:
        d: dict[str, Any] = json.loads(raw)
        return cls(
            id=UUID(d["id"]),
            team=d["team"],
            monthly_budget_usd=Decimal(d["monthly_budget_usd"]),
            rpm=d["rpm"],
            tpm=d["tpm"],
            allowlist=tuple(d["allowlist"]),
            cache_enabled=d["cache_enabled"],
            cache_threshold=None if d["cache_threshold"] is None else Decimal(d["cache_threshold"]),
            status=d["status"],
        )


class Authenticator:
    """Bearer key -> VirtualKey. Redis caches the row for 30 s; Postgres is the fallback."""

    def __init__(self, engine: AsyncEngine, redis: Redis) -> None:
        self._engine = engine
        self._redis = redis

    async def authenticate(self, authorization: str | None) -> VirtualKey:
        raw = parse_bearer(authorization)
        if raw is None:
            raise AuthenticationError("Missing or malformed Authorization header")
        key = await self._lookup(hash_key(raw))
        if key is None or key.status != "active":
            raise AuthenticationError("Invalid API key")
        return key

    async def refresh(self, key_hash: str) -> None:
        """Overwrite the cached row with the DB state after a status change.

        Writing (not deleting) closes the race with an in-flight lookup that read the old row:
        lookups only fill the cache with SET NX, so this overwrite always wins.
        """
        key = await self._load(key_hash)
        try:
            if key is None:
                await self._redis.delete(f"vk:{key_hash}")
            else:
                await self._redis.set(f"vk:{key_hash}", key.to_json(), ex=CACHE_TTL_S)
        except RedisError:
            log.warning("auth_cache_refresh_failed")
            raise

    async def _lookup(self, key_hash: str) -> VirtualKey | None:
        cache_key = f"vk:{key_hash}"
        try:
            cached = await self._redis.get(cache_key)
        except RedisError:
            cached = None
            log.warning("auth_cache_unavailable")
        if cached:
            return VirtualKey.from_json(cached)
        key = await self._load(key_hash)
        if key is None:
            return None
        try:
            await self._redis.set(cache_key, key.to_json(), ex=CACHE_TTL_S, nx=True)
        except RedisError:
            pass
        return key

    async def _load(self, key_hash: str) -> VirtualKey | None:
        async with self._engine.connect() as conn:
            row = (
                (
                    await conn.execute(
                        select(virtual_keys).where(virtual_keys.c.key_hash == key_hash)
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        return VirtualKey(
            id=row["id"],
            team=row["team"],
            monthly_budget_usd=row["monthly_budget_usd"],
            rpm=row["rpm"],
            tpm=row["tpm"],
            allowlist=tuple(row["allowlist"]),
            cache_enabled=row["cache_enabled"],
            cache_threshold=row["cache_threshold"],
            status=row["status"],
        )


def check_allowlist(key: VirtualKey, alias: str) -> None:
    if alias not in key.allowlist:
        raise ModelNotAllowedError(f"This key is not allowed to use the model '{alias}'")
