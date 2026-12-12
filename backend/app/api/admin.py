import secrets
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, field_validator
from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.api.admin_auth import AdminAuth, require_admin
from app.cache.guard import effective_threshold
from app.db import virtual_keys
from app.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.gateway.auth import Authenticator, hash_key
from app.gateway.budget import BudgetTracker
from app.gateway.pipeline import DEFAULT_THRESHOLD
from app.ids import new_id
from app.metering import queries
from app.money import format_usd, round_usd
from app.seed import KEY_PREFIX_LEN

router = APIRouter(prefix="/admin")


async def _reject_raw_key_param(request: Request) -> None:
    """Admin filters are by key_id only; a legacy ?key= must not silently widen to all keys."""
    if "key" in request.query_params:
        raise InvalidRequestError("Use key_id (UUID from /admin/keys); raw keys are not accepted")


guarded = APIRouter(dependencies=[Depends(require_admin), Depends(_reject_raw_key_param)])


class LoginBody(BaseModel):
    username: str
    password: str


@router.post("/auth/login")
async def login(body: LoginBody, request: Request) -> dict[str, Any]:
    admin: AdminAuth = request.app.state.admin
    token, expires_in = admin.login(body.username, body.password)
    return {"access_token": token, "token_type": "bearer", "expires_in": expires_in}


@guarded.get("/usage")
async def usage(
    request: Request,
    key_id: UUID | None = None,
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
) -> dict[str, Any]:
    totals = await queries.usage_totals(request.app.state.engine, key_id, from_, to)
    return {
        "key_id": None if key_id is None else str(key_id),
        "from": from_.isoformat() if from_ else None,
        "to": to.isoformat() if to else None,
        **totals,
    }


@guarded.get("/usage/daily")
async def usage_daily(
    request: Request,
    key_id: UUID | None = None,
    from_: Annotated[date | None, Query(alias="from")] = None,
    to: date | None = None,
) -> dict[str, Any]:
    return {"data": await queries.usage_by_day(request.app.state.engine, key_id, from_, to)}


@guarded.get("/logs")
async def logs(
    request: Request,
    key_id: UUID | None = None,
    status: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    cursor: UUID | None = None,
) -> dict[str, Any]:
    data, next_cursor = await queries.list_logs(
        request.app.state.engine, key_id, status, limit, cursor
    )
    return {"data": data, "next_cursor": next_cursor}


@guarded.get("/keys")
async def keys(request: Request) -> dict[str, Any]:
    budget: BudgetTracker = request.app.state.budget
    out = []
    pipeline = getattr(request.app.state, "pipeline", None)
    overrides = pipeline.cfg.cache_threshold_overrides if pipeline is not None else {}
    for k in await queries.list_virtual_keys(request.app.state.engine):
        own = float(k["cache_threshold"]) if k["cache_threshold"] is not None else DEFAULT_THRESHOLD
        effective = effective_threshold(k["team"], own, overrides)
        spent = await budget.spent(k["id"])
        monthly = round_usd(k["monthly_budget_usd"])
        out.append(
            {
                "id": str(k["id"]),
                "key_prefix": k["key_prefix"],
                "team": k["team"],
                "status": k["status"],
                "monthly_budget_usd": format_usd(monthly),
                "spent_month_usd": format_usd(spent),
                "remaining_usd": format_usd(max(monthly - spent, Decimal(0))),
                "rpm": k["rpm"],
                "tpm": k["tpm"],
                "allowlist": list(k["allowlist"]),
                "cache_enabled": k["cache_enabled"],
                "cache_threshold": None
                if k["cache_threshold"] is None
                else str(k["cache_threshold"]),
                # What the gateway applies: the gateway.json override if present, else the key's own.
                "cache_threshold_effective": f"{effective:.3f}",
            }
        )
    return {"data": out}


class CreateKeyBody(BaseModel):
    team: str = Field(min_length=1, max_length=100)
    allowlist: list[str] = Field(min_length=1)
    rpm: int = Field(gt=0, le=1_000_000)
    monthly_budget_usd: Decimal = Field(gt=0, max_digits=20, decimal_places=9)
    cache_enabled: bool
    cache_threshold: Decimal | None = Field(default=None, ge=0, le=1, decimal_places=3)

    @field_validator("monthly_budget_usd", mode="before")
    @classmethod
    def _money_is_string(cls, v: Any) -> Any:
        if isinstance(v, float):
            raise ValueError("monthly_budget_usd must be a decimal string")  # noqa: TRY004
        return v


class PatchKeyBody(BaseModel):
    status: Literal["active", "disabled"]


@guarded.get("/aliases")
async def aliases(request: Request) -> dict[str, Any]:
    return {"data": list(request.app.state.pipeline.cfg.model_aliases)}


@guarded.post("/keys", status_code=201)
async def create_key(body: CreateKeyBody, request: Request) -> dict[str, Any]:
    aliases = request.app.state.pipeline.cfg.model_aliases
    unknown = sorted(set(body.allowlist) - set(aliases))
    if unknown:
        raise InvalidRequestError(f"Unknown model aliases: {unknown}")
    raw = "prism-sk-" + secrets.token_urlsafe(24)
    key_id = new_id()
    team = body.team.strip()
    engine = request.app.state.engine
    conflict = ConflictError(f"A key for team '{team}' already exists")
    try:
        async with engine.begin() as conn:
            # Friendly check for the common case; UNIQUE(team) (migration 0003) settles races.
            taken = await conn.execute(select(virtual_keys.c.id).where(virtual_keys.c.team == team))
            if taken.first() is not None:
                raise conflict
            await conn.execute(
                virtual_keys.insert().values(
                    id=key_id,
                    key_hash=hash_key(raw),
                    key_prefix=raw[:KEY_PREFIX_LEN],
                    team=team,
                    monthly_budget_usd=body.monthly_budget_usd,
                    rpm=body.rpm,
                    allowlist=list(dict.fromkeys(body.allowlist)),
                    cache_enabled=body.cache_enabled,
                    cache_threshold=body.cache_threshold,
                    status="active",
                )
            )
    except IntegrityError:
        raise conflict from None
    return {"id": str(key_id), "team": team, "key_prefix": raw[:KEY_PREFIX_LEN], "key": raw}


@guarded.patch("/keys/{key_id}")
async def patch_key(key_id: UUID, body: PatchKeyBody, request: Request) -> dict[str, Any]:
    engine = request.app.state.engine
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                update(virtual_keys)
                .where(virtual_keys.c.id == key_id)
                .values(status=body.status)
                .returning(virtual_keys.c.key_hash)
            )
        ).first()
    if row is None:
        raise NotFoundError("Key not found")
    auth: Authenticator = request.app.state.auth
    try:
        await auth.refresh(row.key_hash)
    except RedisError:
        raise ServiceUnavailableError(
            "Status saved but the auth cache could not be cleared; it applies within 30 s"
        ) from None
    return {"id": str(key_id), "status": body.status}


@guarded.get("/providers/health")
async def providers_health(request: Request) -> dict[str, Any]:
    pipeline = request.app.state.pipeline
    health = pipeline.health
    if health is None:
        return {"window_s": None, "data": []}
    return {
        "window_s": pipeline.cfg.degradation.window_s,
        "data": await health.snapshot(p.name for p in pipeline.cfg.providers),
    }


@guarded.get("/cache/stats")
async def cache_stats(request: Request) -> dict[str, int]:
    cache = getattr(request.app.state, "cache", None)
    if cache is None:
        return {"entries": 0, "live_entries": 0, "total_hits": 0}
    return await cache.stats()


router.include_router(guarded)
