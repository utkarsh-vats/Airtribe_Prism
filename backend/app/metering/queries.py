from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import request_logs, usage_daily, virtual_keys
from app.errors import NotFoundError
from app.gateway.auth import hash_key
from app.money import format_usd


async def resolve_key(engine: AsyncEngine, raw: str) -> UUID:
    """`key` query params accept the raw virtual key (as in the brief) or the key's UUID."""
    try:
        return UUID(raw)
    except ValueError:
        pass
    async with engine.connect() as conn:
        found = (
            await conn.execute(
                select(virtual_keys.c.id).where(virtual_keys.c.key_hash == hash_key(raw))
            )
        ).scalar_one_or_none()
    if found is None:
        raise NotFoundError("Unknown key")
    return found


def _window(stmt: Any, key_id: UUID | None, start: date | None, end: date | None) -> Any:
    if key_id is not None:
        stmt = stmt.where(usage_daily.c.key_id == key_id)
    if start is not None:
        stmt = stmt.where(usage_daily.c.day >= start)
    if end is not None:
        stmt = stmt.where(usage_daily.c.day <= end)
    return stmt


def _sums() -> list[Any]:
    u = usage_daily.c
    return [
        func.coalesce(func.sum(u.requests), 0).label("requests"),
        func.coalesce(func.sum(u.prompt_tokens), 0).label("prompt_tokens"),
        func.coalesce(func.sum(u.completion_tokens), 0).label("completion_tokens"),
        func.coalesce(func.sum(u.cost_usd), 0).label("cost_usd"),
        func.coalesce(func.sum(u.cache_hits), 0).label("cache_hits"),
        func.coalesce(func.sum(u.rejections), 0).label("rejections"),
    ]


def _shape(row: Any) -> dict[str, Any]:
    return {
        "requests": int(row["requests"]),
        "prompt_tokens": int(row["prompt_tokens"]),
        "completion_tokens": int(row["completion_tokens"]),
        "cost_usd": format_usd(row["cost_usd"]),
        "cache_hits": int(row["cache_hits"]),
        "rejections": int(row["rejections"]),
    }


async def usage_totals(
    engine: AsyncEngine, key_id: UUID | None, start: date | None, end: date | None
) -> dict[str, Any]:
    async with engine.connect() as conn:
        row = (await conn.execute(_window(select(*_sums()), key_id, start, end))).mappings().one()
    return _shape(row)


async def usage_by_day(
    engine: AsyncEngine, key_id: UUID | None, start: date | None, end: date | None
) -> list[dict[str, Any]]:
    stmt = _window(select(usage_daily.c.day, *_sums()), key_id, start, end)
    stmt = stmt.group_by(usage_daily.c.day).order_by(usage_daily.c.day)
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).mappings().all()
    return [{"day": r["day"].isoformat(), **_shape(r)} for r in rows]


def _log_json(r: Any) -> dict[str, Any]:
    out = {k: v for k, v in r.items() if k not in ("id", "key_id", "cost_usd", "created_at")}
    out["id"] = str(r["id"])
    out["key_id"] = None if r["key_id"] is None else str(r["key_id"])
    out["cost_usd"] = format_usd(r["cost_usd"])
    out["created_at"] = r["created_at"].isoformat()
    return out


async def list_logs(
    engine: AsyncEngine, key_id: UUID | None, status: str | None, limit: int, cursor: UUID | None
) -> tuple[list[dict[str, Any]], str | None]:
    """Newest first; keyset on id (UUIDv7 is time-ordered). `cursor` is the last id seen."""
    stmt = select(request_logs).order_by(request_logs.c.id.desc()).limit(limit + 1)
    if key_id is not None:
        stmt = stmt.where(request_logs.c.key_id == key_id)
    if status is not None:
        stmt = stmt.where(request_logs.c.status == status)
    if cursor is not None:
        stmt = stmt.where(request_logs.c.id < cursor)
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).mappings().all()
    page = rows[:limit]
    next_cursor = str(page[-1]["id"]) if len(rows) > limit else None
    return [_log_json(r) for r in page], next_cursor


async def list_virtual_keys(engine: AsyncEngine) -> list[Any]:
    cols = [c for c in virtual_keys.c if c.name != "key_hash"]  # never expose hashes
    async with engine.connect() as conn:
        return list(
            (await conn.execute(select(*cols).order_by(virtual_keys.c.team))).mappings().all()
        )
