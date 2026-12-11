import random
from collections.abc import AsyncIterator

import httpx
import pytest
from pwdlib import PasswordHash
from redis.asyncio import Redis

from app.api.admin_auth import AdminAuth
from app.config import DegradationConfig, load_config
from app.gateway.executor import Executor, Target
from app.gateway.health import ProviderHealth
from app.main import create_app
from app.metering.events import RequestTrace
from app.metering.pricing import load_prices
from app.providers.base import ChatRequest, ErrorKind, ProviderError
from app.providers.fake import FakeAdapter
from app.settings import get_settings
from tests.test_config import DATA, PRICES

REQ = ChatRequest("x", [{"role": "user", "content": "hi"}])
CFG = DegradationConfig(window_s=60, error_rate=0.5, p95_ms=5000)


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(get_settings().redis_url.rsplit("/", 1)[0] + "/15")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


class Clock:
    now = 1_000_000

    def __call__(self) -> int:
        return self.now


async def test_snapshot_counts_error_rate_and_p95(redis: Redis) -> None:
    clock = Clock()
    h = ProviderHealth(redis, CFG, clock)
    for ms in range(10, 210, 10):  # 20 ok attempts: 10..200 ms
        await h.record("alpha", True, ms)
    (snap,) = await h.snapshot(["alpha"])
    assert snap == {
        "provider": "alpha",
        "attempts": 20,
        "error_rate": 0.0,
        "p95_ms": 190,
        "status": "healthy",
    }
    (idle,) = await h.snapshot(["beta"])
    assert idle["attempts"] == 0 and idle["p95_ms"] is None and idle["status"] == "healthy"


async def test_degraded_on_error_rate_or_p95_and_window_expiry(redis: Redis) -> None:
    clock = Clock()
    h = ProviderHealth(redis, CFG, clock)
    await h.record("alpha", True, 20)
    await h.record("alpha", False, 30)  # 1 of 2 = 50%
    assert (await h.snapshot(["alpha"]))[0]["status"] == "degraded"
    await h.record("beta", True, 5001)  # no errors but p95 over the limit
    assert (await h.snapshot(["beta"]))[0]["status"] == "degraded"
    await h.record("gamma", True, 5000)  # exactly at the limit is fine
    assert (await h.snapshot(["gamma"]))[0]["status"] == "healthy"
    clock.now += 61_000  # window passed: all samples drop out
    assert [s["attempts"] for s in await h.snapshot(["alpha", "beta"])] == [0, 0]


async def test_executor_records_each_attempt(redis: Redis) -> None:
    cfg = load_config(DATA / "gateway.json", load_prices(PRICES))
    alpha, beta = FakeAdapter("alpha"), FakeAdapter("beta")
    alpha.queue(ProviderError(ErrorKind.DOWN, None, "x"))
    health = ProviderHealth(redis, CFG, Clock())

    async def no_sleep(_: float) -> None:
        return None

    ex = Executor(
        cfg, {"alpha": alpha, "beta": beta}, sleep=no_sleep, rng=random.Random(1), health=health
    )
    chain = [Target("alpha", "alpha-small"), Target("beta", "beta-small")]
    await ex.complete(chain, REQ, RequestTrace("fast"))
    a, b = await health.snapshot(["alpha", "beta"])
    assert (a["attempts"], a["error_rate"]) == (1, 1.0) and a["status"] == "degraded"
    assert (b["attempts"], b["error_rate"]) == (1, 0.0)

    alpha.queue(ProviderError(ErrorKind.CLIENT, 400, "bad"))  # a 4xx is not a health failure
    with pytest.raises(Exception):  # noqa: B017  (InvalidRequestError)
        await ex.complete(chain, REQ, RequestTrace("fast"))
    assert (await health.snapshot(["alpha"]))[0]["error_rate"] == 0.5


async def test_admin_providers_health_endpoint(redis: Redis) -> None:
    cfg = load_config(DATA / "gateway.json", load_prices(PRICES))
    health = ProviderHealth(redis, cfg.degradation)
    await health.record("alpha", False, 40)
    await health.record("alpha", True, 60)
    app = create_app()
    app.state.admin = AdminAuth("admin", PasswordHash.recommended().hash("pw"), "s" * 40)
    app.state.pipeline = type("P", (), {"cfg": cfg, "health": health, "providers": {}})()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get("/admin/providers/health")).status_code == 401
        token = (
            await c.post("/admin/auth/login", json={"username": "admin", "password": "pw"})
        ).json()["access_token"]
        r = await c.get("/admin/providers/health", headers={"Authorization": f"Bearer {token}"})
    body = r.json()
    assert r.status_code == 200 and body["window_s"] == 60
    by = {p["provider"]: p for p in body["data"]}
    assert set(by) == {"alpha", "beta", "gemini", "openrouter"}
    assert by["alpha"]["attempts"] == 2 and by["alpha"]["status"] == "degraded"
    assert by["beta"]["attempts"] == 0 and by["beta"]["status"] == "healthy"


async def test_health() -> None:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
