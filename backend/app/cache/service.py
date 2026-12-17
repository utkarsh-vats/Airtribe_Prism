from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import cache_entries
from app.ids import new_id

TTL = timedelta(hours=24)


@dataclass(frozen=True)
class CacheHit:
    message: dict[str, Any]
    model: str
    served_by: str
    finish_reason: str = "stop"  # entries stored before this was kept have no value
    answered_alias: str | None = None  # set when another alias answered (an escalation)


class CacheService:
    """Scoped semantic lookup: every scope filter is in the WHERE, the threshold on top."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def lookup(
        self,
        key_id: UUID,
        alias: str,
        sys_hash: str,
        guard: str,
        embedding: list[float],
        threshold: float,
        now: datetime | None = None,
    ) -> CacheHit | None:
        now = now or datetime.now(UTC)
        c = cache_entries.c
        distance = c.embedding.cosine_distance(embedding)
        stmt = (
            select(c.id, c.response, c.served_by, (1 - distance).label("score"))
            .where(
                c.key_id == key_id,
                c.alias == alias,
                c.sys_hash == sys_hash,
                c.guard_hash == guard,
                c.expires_at > now,
            )
            .order_by(distance)
            .limit(1)
        )
        async with self._engine.begin() as conn:
            row = (await conn.execute(stmt)).mappings().first()
            if row is None or row["score"] < threshold:
                return None
            await conn.execute(
                update(cache_entries).where(c.id == row["id"]).values(hit_count=c.hit_count + 1)
            )
        resp = row["response"]
        return CacheHit(
            resp["message"],
            resp.get("model", alias),
            row["served_by"],
            resp.get("finish_reason") or "stop",
            resp.get("answered_alias"),
        )

    async def store(
        self,
        key_id: UUID,
        alias: str,
        sys_hash: str,
        guard: str,
        embedding: list[float],
        prompt_text: str,
        message: dict[str, Any],
        model: str,
        served_by: str,
        now: datetime | None = None,
        finish_reason: str = "stop",
        answered_alias: str | None = None,
    ) -> None:
        now = now or datetime.now(UTC)
        async with self._engine.begin() as conn:
            await conn.execute(
                insert(cache_entries).values(
                    id=new_id(),
                    key_id=key_id,
                    alias=alias,
                    sys_hash=sys_hash,
                    guard_hash=guard,
                    embedding=embedding,
                    prompt_text=prompt_text,
                    response={
                        "message": message,
                        "model": model,
                        "served_by": served_by,
                        "finish_reason": finish_reason,
                        **({"answered_alias": answered_alias} if answered_alias else {}),
                    },
                    served_by=served_by,
                    expires_at=now + TTL,
                )
            )

    async def stats(self, now: datetime | None = None) -> dict[str, int]:
        now = now or datetime.now(UTC)
        c = cache_entries.c
        stmt = select(
            func.count().label("entries"),
            func.count().filter(c.expires_at > now).label("live"),
            func.coalesce(func.sum(c.hit_count), 0).label("hits"),
        )
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).mappings().one()
        return {
            "entries": int(row["entries"]),
            "live_entries": int(row["live"]),
            "total_hits": int(row["hits"]),
        }
