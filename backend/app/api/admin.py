from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from app.api.admin_auth import AdminAuth, require_admin
from app.errors import InvalidRequestError
from app.gateway.budget import BudgetTracker
from app.metering import queries
from app.money import format_usd, round_usd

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
    for k in await queries.list_virtual_keys(request.app.state.engine):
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
            }
        )
    return {"data": out}


@guarded.get("/cache/stats")
async def cache_stats(request: Request) -> dict[str, int]:
    cache = getattr(request.app.state, "cache", None)
    if cache is None:
        return {"entries": 0, "live_entries": 0, "total_hits": 0}
    return await cache.stats()


router.include_router(guarded)
