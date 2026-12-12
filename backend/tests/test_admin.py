import time
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import jwt
import pytest
from pwdlib import PasswordHash
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.api.admin_auth import AdminAuth
from app.db import request_logs, usage_daily, virtual_keys
from app.gateway.auth import Authenticator, hash_key
from app.gateway.budget import BudgetTracker
from app.ids import new_id
from app.main import create_app
from app.settings import get_settings

SECRET = "test-secret-not-weak-and-32-bytes-long"
PASSWORD = "correct horse"
RAW = "sk-admin-test"
KEY_ID = new_id()


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(get_settings().redis_url.rsplit("/", 1)[0] + "/15")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


def _log(status: str, key_id=KEY_ID) -> dict:
    return {
        "id": new_id(),
        "key_id": key_id,
        "requested_model": "fast",
        "status": status,
        "cache": "miss",
        "latency_ms": 5,
        "cost_usd": Decimal("0.00045"),
        "provider_cost_usd": Decimal("0.0004"),
        "prompt_tokens": 1000,
        "completion_tokens": 500,
    }


@pytest.fixture
async def client(engine: AsyncEngine, redis: Redis) -> AsyncIterator[httpx.AsyncClient]:
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE virtual_keys, request_logs, usage_daily"))
        await conn.execute(
            virtual_keys.insert().values(
                id=KEY_ID,
                key_hash=hash_key(RAW),
                key_prefix=RAW[:12],
                team="search",
                monthly_budget_usd=Decimal(5),
                rpm=60,
                allowlist=["fast"],
                cache_enabled=True,
                status="active",
            )
        )
        for i in range(7):
            await conn.execute(request_logs.insert().values(_log("ok" if i % 2 else "cache_hit")))
        today = datetime.now(UTC).date()
        for day, model, reqs, cost, hits in [
            (date(2020, 1, 1), "alpha-small", 10, "1", 0),
            (today, "alpha-small", 3, "0.00135", 0),
            (today, "-", 2, "0", 2),
        ]:
            await conn.execute(
                usage_daily.insert().values(
                    key_id=KEY_ID,
                    day=day,
                    model=model,
                    requests=reqs,
                    prompt_tokens=reqs * 1000,
                    completion_tokens=reqs * 500,
                    cost_usd=Decimal(cost),
                    provider_cost_usd=Decimal(cost) / 2,
                    cache_hits=hits,
                )
            )
    app = create_app()
    app.state.engine = engine
    app.state.budget = BudgetTracker(redis, engine)
    app.state.auth = Authenticator(engine, redis)
    app.state.admin = AdminAuth("admin", PasswordHash.recommended().hash(PASSWORD), SECRET)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def _auth(c: httpx.AsyncClient) -> dict[str, str]:
    r = await c.post("/admin/auth/login", json={"username": "admin", "password": PASSWORD})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def test_login_ok(client: httpx.AsyncClient) -> None:
    r = await client.post("/admin/auth/login", json={"username": "admin", "password": PASSWORD})
    body = r.json()
    assert r.status_code == 200 and body["expires_in"] == 1800
    claims = jwt.decode(body["access_token"], SECRET, algorithms=["HS256"])
    assert claims["exp"] - claims["iat"] == 1800


@pytest.mark.parametrize("user,pw", [("admin", "nope"), ("root", PASSWORD)])
async def test_login_fail(client: httpx.AsyncClient, user: str, pw: str) -> None:
    r = await client.post("/admin/auth/login", json={"username": user, "password": pw})
    assert r.status_code == 401
    assert r.json()["error"]["type"] == "authentication_error"


async def test_login_unconfigured_is_503(client: httpx.AsyncClient) -> None:
    client._transport.app.state.admin = AdminAuth("admin", "", "change-me")  # type: ignore[attr-defined]
    r = await client.post("/admin/auth/login", json={"username": "admin", "password": "x"})
    assert r.status_code == 503


async def test_guard(client: httpx.AsyncClient) -> None:
    assert (await client.get("/admin/usage")).status_code == 401
    bad = {"Authorization": "Bearer not-a-jwt"}
    assert (await client.get("/admin/usage", headers=bad)).status_code == 401
    now = int(time.time())
    expired = jwt.encode({"sub": "admin", "iat": now - 3600, "exp": now - 1800}, SECRET, "HS256")
    assert (
        await client.get("/admin/usage", headers={"Authorization": f"Bearer {expired}"})
    ).status_code == 401
    # a virtual key is not an admin credential
    assert (
        await client.get("/admin/keys", headers={"Authorization": f"Bearer {RAW}"})
    ).status_code == 401


async def test_usage_totals_and_filters(client: httpx.AsyncClient) -> None:
    h = await _auth(client)
    today = datetime.now(UTC).date().isoformat()
    r = await client.get(
        "/admin/usage", params={"key_id": str(KEY_ID), "from": today, "to": today}, headers=h
    )
    assert r.status_code == 200
    assert r.json() == {
        "key_id": str(KEY_ID),
        "from": today,
        "to": today,
        "requests": 5,
        "prompt_tokens": 5000,
        "completion_tokens": 2500,
        "cost_usd": "0.00135",
        "billed_usd": "0.00135",
        "provider_cost_usd": "0.000675",
        "margin_usd": "0.000675",
        "cache_hits": 2,
        "rejections": 0,
    }
    everything = (await client.get("/admin/usage", headers=h)).json()
    assert everything["requests"] == 15 and everything["cost_usd"] == "1.00135"
    legacy = await client.get("/admin/usage", params={"key": RAW}, headers=h)
    assert legacy.status_code == 400 and RAW not in legacy.text  # never widens to all keys
    assert (
        await client.get("/admin/usage", params={"key_id": "ghost"}, headers=h)
    ).status_code == 400


async def test_usage_daily_shape(client: httpx.AsyncClient) -> None:
    h = await _auth(client)
    data = (
        await client.get("/admin/usage/daily", params={"key_id": str(KEY_ID)}, headers=h)
    ).json()["data"]
    assert data[0]["day"] == "2020-01-01" and len(data) == 2
    assert set(data[1]) == {
        "day",
        "requests",
        "prompt_tokens",
        "completion_tokens",
        "cost_usd",
        "billed_usd",
        "provider_cost_usd",
        "margin_usd",
        "cache_hits",
        "rejections",
    }


async def test_logs_cursor_pagination_and_filters(client: httpx.AsyncClient) -> None:
    h = await _auth(client)
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params = {"limit": 3, **({"cursor": cursor} if cursor else {})}
        body = (await client.get("/admin/logs", params=params, headers=h)).json()
        seen += [row["id"] for row in body["data"]]
        pages += 1
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert pages == 3 and len(seen) == 7 == len(set(seen))
    assert seen == sorted(seen, reverse=True)  # newest first
    first = (await client.get("/admin/logs", params={"limit": 1}, headers=h)).json()["data"][0]
    assert (
        first["cost_usd"] == "0.00045"
        and first["provider_cost_usd"] == "0.0004"
        and first["key_id"] == str(KEY_ID)
    )
    only_ok = (
        await client.get("/admin/logs", params={"status": "ok", "key_id": str(KEY_ID)}, headers=h)
    ).json()
    assert len(only_ok["data"]) == 3 and {r["status"] for r in only_ok["data"]} == {"ok"}
    assert (await client.get("/admin/logs", params={"limit": 0}, headers=h)).status_code == 400


async def test_keys_listing_has_no_hashes_and_month_spend(client: httpx.AsyncClient) -> None:
    h = await _auth(client)
    r = await client.get("/admin/keys", headers=h)
    (k,) = r.json()["data"]
    assert "key_hash" not in k and RAW not in r.text
    assert (k["team"], k["allowlist"], k["monthly_budget_usd"]) == ("search", ["fast"], "5")
    assert k["spent_month_usd"] == "0.00135"  # this month's usage_daily only
    assert k["remaining_usd"] == "4.99865"


async def test_keys_listing_reports_effective_cache_threshold(client: httpx.AsyncClient) -> None:
    from types import SimpleNamespace

    h = await _auth(client)
    app = client._transport.app  # type: ignore[attr-defined]
    (k,) = (await client.get("/admin/keys", headers=h)).json()["data"]
    assert k["cache_threshold"] is None and k["cache_threshold_effective"] == "0.920"  # default
    async with app.state.engine.begin() as conn:
        await conn.execute(text("UPDATE virtual_keys SET cache_threshold = 0.9"))
    (k,) = (await client.get("/admin/keys", headers=h)).json()["data"]
    assert k["cache_threshold"] == "0.900" and k["cache_threshold_effective"] == "0.900"
    limits = SimpleNamespace(max_body_bytes=1_000_000)
    app.state.pipeline = SimpleNamespace(
        cfg=SimpleNamespace(cache_threshold_overrides={"*": 0.859}, limits=limits)
    )
    (k,) = (await client.get("/admin/keys", headers=h)).json()["data"]
    assert k["cache_threshold"] == "0.900" and k["cache_threshold_effective"] == "0.859"
    app.state.pipeline = SimpleNamespace(
        cfg=SimpleNamespace(cache_threshold_overrides={"search": 0.5}, limits=limits)
    )
    (k,) = (await client.get("/admin/keys", headers=h)).json()["data"]
    assert k["cache_threshold_effective"] == "0.500"
