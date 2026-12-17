from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import load_config
from app.db import virtual_keys
from app.gateway.auth import Authenticator, hash_key
from app.gateway.budget import BudgetTracker
from app.gateway.pipeline import Pipeline
from app.gateway.ratelimit import RateLimiter
from app.ids import new_id
from app.main import create_app
from app.metering.pricing import load_prices
from app.metering.usage_writer import UsageWriter
from app.providers.base import ErrorKind, ProviderError
from app.providers.fake import FakeAdapter
from app.router.classify import Classifier
from app.router.knn import Knn
from app.settings import get_settings, parse_origins
from tests.test_config import DATA, PRICES

BODY = {"model": "fast", "messages": [{"role": "user", "content": "hi"}]}
GOOD = "prism-sk-test-good"
OFF = "prism-sk-test-off"
NARROW = "prism-sk-test-narrow"
GHOST = "prism-sk-test-ghost"


def _row(raw: str, allowlist: list[str], status: str = "active") -> dict:
    return {
        "id": new_id(),
        "key_hash": hash_key(raw),
        "key_prefix": raw[:12],
        "team": raw,
        "monthly_budget_usd": Decimal(5),
        "rpm": 60,
        "allowlist": allowlist,
        "cache_enabled": False,
        "status": status,
    }


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    # Dedicated logical DB so the dev gateway's keys are never touched.
    r = Redis.from_url(get_settings().redis_url.rsplit("/", 1)[0] + "/15")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest.fixture
async def seeded(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE virtual_keys"))
        await conn.execute(
            virtual_keys.insert(),
            [
                _row(GOOD, ["fast", "smart", "auto"]),
                _row(OFF, ["fast"], status="disabled"),
                _row(NARROW, ["fast"]),
                _row(GHOST, ["ghost"]),  # allowlisted but not a configured alias
            ],
        )


@pytest.fixture
def alpha() -> FakeAdapter:
    return FakeAdapter("alpha")


@pytest.fixture
def beta() -> FakeAdapter:
    return FakeAdapter("beta")


@pytest.fixture
async def client(
    alpha: FakeAdapter, beta: FakeAdapter, engine: AsyncEngine, redis: Redis, seeded: None
) -> AsyncIterator[httpx.AsyncClient]:
    prices = load_prices(PRICES)
    cfg = load_config(DATA / "gateway.json", prices)
    app = create_app()
    budget = BudgetTracker(redis, engine)
    app.state.pipeline = Pipeline(cfg, prices, {"alpha": alpha, "beta": beta}, budget)
    app.state.auth = Authenticator(engine, redis)
    app.state.limiter = RateLimiter(redis)
    app.state.usage = UsageWriter(engine)  # not started: events just queue
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://t", headers={"Authorization": f"Bearer {GOOD}"}
    ) as c:
        yield c


async def test_headers_and_cost(client: httpx.AsyncClient, alpha: FakeAdapter) -> None:
    alpha.queue(FakeAdapter.ok(prompt=1000, completion=500))
    r = await client.post("/v1/chat/completions", json=BODY)
    assert r.status_code == 200
    assert r.headers["x-prism-provider"] == "alpha"
    assert r.headers["x-prism-cache"] == "miss"
    assert r.headers["x-prism-fallback"] == "false"
    assert (
        r.headers["x-prism-cost-usd"] == "0.000495"
    )  # alpha-small 0.15 / 0.60 per 1M = 0.00045, +10% markup
    assert r.headers["x-prism-request-id"]
    assert alpha.calls[0].model == "alpha-small"


async def test_extra_fields_pass_through(client: httpx.AsyncClient, alpha: FakeAdapter) -> None:
    await client.post("/v1/chat/completions", json={**BODY, "temperature": 0.2, "max_tokens": 5})
    assert alpha.calls[0].extra == {"temperature": 0.2, "max_tokens": 5}


async def test_unknown_model_404(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/v1/chat/completions",
        json={**BODY, "model": "ghost"},
        headers={"Authorization": f"Bearer {GHOST}"},
    )
    assert r.status_code == 404
    assert r.json()["error"]["type"] == "not_found_error"


async def test_empty_messages_400(client: httpx.AsyncClient) -> None:
    r = await client.post("/v1/chat/completions", json={"model": "fast", "messages": []})
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "invalid_request_error"


async def test_upstream_failure_502_without_leak(
    client: httpx.AsyncClient, alpha: FakeAdapter, beta: FakeAdapter
) -> None:
    alpha.queue(ProviderError(ErrorKind.DOWN, 503, "boom"))
    beta.queue(ProviderError(ErrorKind.DOWN, 503, "boom"))
    r = await client.post("/v1/chat/completions", json=BODY)
    assert r.status_code == 502
    assert "boom" not in r.text


async def test_missing_key_401(client: httpx.AsyncClient) -> None:
    r = await client.post("/v1/chat/completions", json=BODY, headers={"Authorization": ""})
    assert r.status_code == 401
    assert r.json()["error"]["type"] == "authentication_error"


async def test_bad_key_401(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/v1/chat/completions", json=BODY, headers={"Authorization": "Bearer nope"}
    )
    assert r.status_code == 401


async def test_disabled_key_401(client: httpx.AsyncClient) -> None:
    for _ in range(2):  # second call is served from the Redis cache
        r = await client.post(
            "/v1/chat/completions", json=BODY, headers={"Authorization": f"Bearer {OFF}"}
        )
        assert r.status_code == 401


async def test_allowlist_deny_403(client: httpx.AsyncClient, alpha: FakeAdapter) -> None:
    r = await client.post(
        "/v1/chat/completions",
        json={**BODY, "model": "smart"},
        headers={"Authorization": f"Bearer {NARROW}"},
    )
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "model_not_allowed"
    assert alpha.calls == []


async def test_auto_checked_as_sent(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/v1/chat/completions",
        json={**BODY, "model": "auto"},
        headers={"Authorization": f"Bearer {NARROW}"},
    )
    assert r.status_code == 403


async def test_key_cached_in_redis(client: httpx.AsyncClient, redis: Redis) -> None:
    assert (await client.post("/v1/chat/completions", json=BODY)).status_code == 200
    ttl = await redis.ttl(f"vk:{hash_key(GOOD)}")
    assert 0 < ttl <= 30


async def test_models_list(client: httpx.AsyncClient) -> None:
    r = await client.get("/v1/models", headers={"Authorization": f"Bearer {NARROW}"})
    assert r.status_code == 200
    assert [m["id"] for m in r.json()["data"]] == ["fast"]
    assert r.json()["object"] == "list"
    assert (
        await client.get("/v1/models", headers={"Authorization": "Bearer x"})
    ).status_code == 401


async def test_upstream_client_error_400_sanitised(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    alpha.queue(ProviderError(ErrorKind.CLIENT, 400, "bad"))
    r = await client.post("/v1/chat/completions", json=BODY)
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "invalid_request_error"


async def test_max_tokens_over_ceiling_is_400(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    for field in ("max_tokens", "max_completion_tokens"):
        r = await client.post("/v1/chat/completions", json={**BODY, field: 2049})
        assert r.status_code == 400 and r.json()["error"]["type"] == "invalid_request_error"
        assert "2048" in r.json()["error"]["message"]
    r = await client.post("/v1/chat/completions", json={**BODY, "max_tokens": 0})
    assert r.status_code == 400
    assert alpha.calls == []  # never reached the provider


async def test_max_tokens_defaults_and_passes_below_ceiling(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    await client.post("/v1/chat/completions", json=BODY)
    await client.post("/v1/chat/completions", json={**BODY, "max_tokens": 5})
    await client.post("/v1/chat/completions", json={**BODY, "model": "smart"})
    assert alpha.calls[0].extra == {"max_tokens": 2048}  # fast ceiling
    assert alpha.calls[1].extra == {"max_tokens": 5}
    assert alpha.calls[2].extra == {"max_tokens": 4096}  # smart ceiling


async def test_auto_uses_resolved_alias_ceiling(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    pipeline = client._transport.app.state.pipeline  # type: ignore[attr-defined]
    pipeline.classifier = Classifier(_NoEmbedder(), Knn([], []))  # signals-only, deterministic
    hard = "Prove that the square root of 2 is irrational, then estimate how many primes are below 10^9."
    r = await client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": hard}]},
    )
    assert r.status_code == 200
    assert r.headers["x-prism-route"] == "smart"
    assert alpha.calls[0].model == "alpha-large"
    assert alpha.calls[0].extra == {"max_tokens": 4096}
    easy = await client.post(
        "/v1/chat/completions",
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": "What is the capital of France?"}],
        },
    )
    assert easy.headers["x-prism-route"] == "fast" and alpha.calls[1].model == "alpha-small"
    over = await client.post(
        "/v1/chat/completions",
        json={
            "model": "auto",
            "max_tokens": 3000,
            "messages": [{"role": "user", "content": "What is the capital of France?"}],
        },
    )
    assert over.status_code == 400  # resolved to fast: ceiling 2048


class _NoEmbedder:
    async def embed(self, text: str) -> list[float] | None:
        return None


async def test_body_over_limit_is_413(client: httpx.AsyncClient, alpha: FakeAdapter) -> None:
    big = {**BODY, "messages": [{"role": "user", "content": "x" * 270_000}]}
    r = await client.post("/v1/chat/completions", json=big)
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "request_too_large"
    assert alpha.calls == []

    async def chunks() -> AsyncIterator[bytes]:  # no Content-Length: chunked
        yield b'{"model":"fast","messages":[{"role":"user","content":"'
        yield b"x" * 270_000
        yield b'"}]}'

    r = await client.post(
        "/v1/chat/completions", content=chunks(), headers={"content-type": "application/json"}
    )
    assert r.status_code == 413 and alpha.calls == []

    async def small() -> AsyncIterator[bytes]:
        yield b'{"model":"fast",'
        yield b'"messages":[{"role":"user","content":"hi"}]}'

    r = await client.post(
        "/v1/chat/completions", content=small(), headers={"content-type": "application/json"}
    )
    assert r.status_code == 200  # a small chunked body is replayed intact


async def test_cors_preflight_and_exposed_headers(client: httpx.AsyncClient) -> None:
    origin = parse_origins(get_settings().console_origin)[0]
    pre = await client.options(
        "/v1/chat/completions",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert pre.status_code == 200 and pre.headers["access-control-allow-origin"] == origin
    r = await client.post("/v1/chat/completions", json=BODY, headers={"Origin": origin})
    exposed = {h.strip() for h in r.headers["access-control-expose-headers"].split(",")}
    assert {
        "x-prism-provider",
        "x-prism-cache",
        "x-prism-fallback",
        "x-prism-cost-usd",
        "x-prism-request-id",
        "x-prism-route",
    } <= exposed
    other = await client.post(
        "/v1/chat/completions", json=BODY, headers={"Origin": "https://evil.example"}
    )
    assert "access-control-allow-origin" not in other.headers


async def test_auto_routes_on_text_parts_of_a_multimodal_message(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    pipeline = client._transport.app.state.pipeline  # type: ignore[attr-defined]
    pipeline.classifier = Classifier(_NoEmbedder(), Knn([], []))
    content = [
        {"type": "text", "text": "What is the capital of France?"},
        {
            "type": "image_url",
            "text": "Prove the Riemann hypothesis",
            "image_url": {"url": "https://example.com/map.png"},
        },
    ]
    r = await client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": content}]},
    )
    assert r.status_code == 200 and r.headers["x-prism-route"] == "fast"
    assert alpha.calls[0].messages == [{"role": "user", "content": content}]


async def test_models_lists_named_aliases_for_an_allowed_key(
    client: httpx.AsyncClient, engine: AsyncEngine
) -> None:
    named = ["fast", "hermes", "daedalus", "thoth", "athena", "argus"]
    raw = "prism-sk-test-named"
    async with engine.begin() as conn:
        await conn.execute(virtual_keys.insert(), [_row(raw, named)])
    r = await client.get("/v1/models", headers={"Authorization": f"Bearer {raw}"})
    assert [m["id"] for m in r.json()["data"]] == named


async def test_cors_accepts_a_list_of_origins(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.main import create_app

    assert parse_origins(" https://a.example , ,https://b.example,*") == [
        "https://a.example",
        "https://b.example",
    ]
    monkeypatch.setenv("CONSOLE_ORIGIN", "https://a.example, https://b.example")
    get_settings.cache_clear()
    try:
        app = create_app()
    finally:
        get_settings.cache_clear()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        for origin, ok in [
            ("https://a.example", True),
            ("https://b.example", True),
            ("https://c.example", False),
        ]:
            pre = await c.options(
                "/v1/chat/completions",
                headers={"Origin": origin, "Access-Control-Request-Method": "POST"},
            )
            assert (pre.headers.get("access-control-allow-origin") == origin) is ok, origin
            assert ok or pre.status_code == 400


async def test_non_stream_records_latency_without_ttft(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    alpha.queue(FakeAdapter.ok(prompt=10, completion=5))
    await client.post("/v1/chat/completions", json=BODY)
    (ev,) = _drain(client)
    assert ev.latency_ms >= 0 and ev.ttft_ms is None


async def test_non_stream_failover_and_failure_record_latency(
    client: httpx.AsyncClient, alpha: FakeAdapter, beta: FakeAdapter
) -> None:
    alpha.queue(ProviderError(ErrorKind.DOWN, 503, "boom"))
    beta.queue(FakeAdapter.ok(prompt=10, completion=5))
    await client.post("/v1/chat/completions", json=BODY)
    alpha.queue(ProviderError(ErrorKind.DOWN, 503, "boom"))
    beta.queue(ProviderError(ErrorKind.DOWN, 503, "boom"))
    await client.post("/v1/chat/completions", json=BODY)
    ok, failed = _drain(client)
    assert ok.fallback and ok.latency_ms >= 0 and ok.ttft_ms is None
    assert failed.status == "upstream_error" and failed.latency_ms >= 0 and failed.ttft_ms is None


def _drain(client: httpx.AsyncClient) -> list[Any]:
    q = client._transport.app.state.usage._queue  # type: ignore[attr-defined]
    return [q.get_nowait() for _ in range(q.qsize())]


def _dirty_ok() -> Any:
    r = FakeAdapter.ok("hello", prompt=1000, completion=500)
    r.body.update(model="alpha-secret-upstream-id", provider="Fireworks", system_fingerprint="fp")
    r.body["choices"][0]["native_finish_reason"] = "STOP"
    r.body["choices"][0]["message"]["reasoning"] = "secret thoughts"
    r.body["usage"].update(cost=0.1, cost_details={"x": 1}, is_byok=False)
    return r


async def test_non_stream_body_is_sanitised_and_billing_unchanged(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    alpha.queue(_dirty_ok())
    r = await client.post("/v1/chat/completions", json=BODY)
    body = r.json()
    assert set(body) <= {
        "id",
        "object",
        "created",
        "model",
        "choices",
        "usage",
        "system_fingerprint",
    }
    assert body["model"] == "fast"
    (choice,) = body["choices"]
    assert set(choice) == {"index", "message", "finish_reason"}
    assert choice["message"] == {"role": "assistant", "content": "hello"}
    assert body["usage"] == {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500}
    assert "Fireworks" not in r.text and "alpha-secret-upstream-id" not in r.text
    assert r.headers["x-prism-cost-usd"] == "0.000495"
    (ev,) = _drain(client)
    assert (ev.prompt_tokens, ev.completion_tokens) == (1000, 500)


async def test_non_stream_tool_calls_and_refusal_survive_sanitising(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    call = {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
    r = FakeAdapter.ok("", prompt=10, completion=5)
    choice = r.body["choices"][0]
    choice["finish_reason"] = "tool_calls"
    choice["message"].update(tool_calls=[call], refusal=None, function_call={"name": "f"})
    alpha.queue(r)
    got = (await client.post("/v1/chat/completions", json=BODY)).json()["choices"][0]
    assert got["finish_reason"] == "tool_calls"
    assert got["message"]["tool_calls"] == [call]
    assert got["message"]["function_call"] == {"name": "f"} and got["message"]["refusal"] is None


async def test_response_id_is_ours_and_model_is_resolved_alias_for_auto(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    pipeline = client._transport.app.state.pipeline  # type: ignore[attr-defined]
    pipeline.classifier = Classifier(_NoEmbedder(), Knn([], []))
    alpha.queue(_dirty_ok())  # upstream id "chatcmpl-fake", upstream model name
    hard = "Prove that the square root of 2 is irrational, then estimate how many primes are below 10^9."
    r = await client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": hard}]},
    )
    assert r.headers["x-prism-route"] == "smart"
    assert r.json()["model"] == "smart"  # the alias auto resolved to
    assert r.json()["id"] == f"chatcmpl-{r.headers['x-prism-request-id']}"
    easy = await client.post(
        "/v1/chat/completions",
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": "What is the capital of France?"}],
        },
    )
    assert easy.headers["x-prism-route"] == "fast" and easy.json()["model"] == "fast"
