import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace

import httpx
import pytest
from pwdlib import PasswordHash
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from structlog.testing import capture_logs

from app.api.admin_auth import AdminAuth
from app.gateway.auth import Authenticator, hash_key
from app.gateway.budget import BudgetTracker
from app.main import create_app
from app.settings import get_settings

SECRET = "test-secret-not-weak-and-32-bytes-long"
PASSWORD = "correct horse"
ALIASES = {"fast": object(), "smart": object()}


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(get_settings().redis_url.rsplit("/", 1)[0] + "/15")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest.fixture
async def client(engine: AsyncEngine, redis: Redis) -> AsyncIterator[httpx.AsyncClient]:
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE virtual_keys, request_logs, usage_daily"))
    app = create_app()
    app.state.engine = engine
    app.state.auth = Authenticator(engine, redis)
    app.state.budget = BudgetTracker(redis, engine)
    app.state.pipeline = SimpleNamespace(
        cfg=SimpleNamespace(
            model_aliases=ALIASES,
            cache_threshold_overrides={},
            limits=SimpleNamespace(max_body_bytes=1_000_000),
        )
    )
    app.state.admin = AdminAuth("admin", PasswordHash.recommended().hash(PASSWORD), SECRET)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/admin/auth/login", json={"username": "admin", "password": PASSWORD})
        c.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        yield c


def _body(**over: object) -> dict[str, object]:
    return {
        "team": "growth",
        "allowlist": ["fast"],
        "rpm": 30,
        "monthly_budget_usd": "2.50",
        "cache_enabled": True,
        **over,
    }


async def _models(c: httpx.AsyncClient, key: str) -> httpx.Response:
    # a bare request: no admin header, only the virtual key
    return await httpx.AsyncClient(transport=c._transport, base_url="http://t").get(
        "/v1/models", headers={"Authorization": f"Bearer {key}"}
    )


async def test_create_key_works_and_raw_key_is_not_stored(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    with capture_logs() as logs:
        r = await client.post("/admin/keys", json=_body())
    assert r.status_code == 201
    body = r.json()
    raw = body["key"]
    assert raw.startswith("prism-sk-") and body["key_prefix"] == raw[:12]
    assert (await _models(client, raw)).json()["data"][0]["id"] == "fast"

    async with engine.connect() as conn:
        row = (await conn.execute(text("SELECT * FROM virtual_keys"))).mappings().one()
        dump = " ".join(str(v) for v in row.values())
    assert raw not in dump and row["key_hash"] == hash_key(raw)
    assert str(row["monthly_budget_usd"]) == "2.500000000"
    assert raw not in str(logs)

    listing = (await client.get("/admin/keys")).json()["data"]
    assert raw not in str(listing)


async def test_disable_takes_effect_on_next_request_then_enable(client: httpx.AsyncClient) -> None:
    created = (await client.post("/admin/keys", json=_body())).json()
    assert (await _models(client, created["key"])).status_code == 200  # warms the auth cache

    r = await client.patch(f"/admin/keys/{created['id']}", json={"status": "disabled"})
    assert r.status_code == 200 and r.json()["status"] == "disabled"
    assert (await _models(client, created["key"])).status_code == 401

    await client.patch(f"/admin/keys/{created['id']}", json={"status": "active"})
    assert (await _models(client, created["key"])).status_code == 200


async def test_unknown_alias_is_400(client: httpx.AsyncClient) -> None:
    r = await client.post("/admin/keys", json=_body(allowlist=["fast", "nope"]))
    assert r.status_code == 400 and "nope" in r.json()["error"]["message"]


async def test_duplicate_team_is_409(client: httpx.AsyncClient) -> None:
    assert (await client.post("/admin/keys", json=_body())).status_code == 201
    r = await client.post("/admin/keys", json=_body())
    assert r.status_code == 409


async def test_float_money_is_rejected(client: httpx.AsyncClient) -> None:
    r = await client.post("/admin/keys", json=_body(monthly_budget_usd=2.5))
    assert r.status_code == 400


async def test_patch_unknown_key_is_404_and_requires_admin(client: httpx.AsyncClient) -> None:
    r = await client.patch(
        "/admin/keys/00000000-0000-0000-0000-000000000000", json={"status": "disabled"}
    )
    assert r.status_code == 404
    anon = httpx.AsyncClient(transport=client._transport, base_url="http://t")
    assert (await anon.post("/admin/keys", json=_body())).status_code == 401


async def test_concurrent_duplicate_team_one_201_one_409(client: httpx.AsyncClient) -> None:
    rs = await asyncio.gather(
        *(client.post("/admin/keys", json=_body(team="race")) for _ in range(2))
    )
    assert sorted(r.status_code for r in rs) == [201, 409]


async def test_large_budget_accepted(client: httpx.AsyncClient) -> None:
    r = await client.post("/admin/keys", json=_body(monthly_budget_usd="12345.67"))
    assert r.status_code == 201
