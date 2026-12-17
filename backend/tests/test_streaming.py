import asyncio
import json
from collections.abc import AsyncIterator
from decimal import Decimal

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import load_config
from app.db import virtual_keys
from app.gateway import streaming
from app.gateway.auth import Authenticator, hash_key
from app.gateway.budget import BudgetTracker
from app.gateway.executor import OpenedStream, Target
from app.gateway.pipeline import Pipeline
from app.gateway.ratelimit import RateLimiter
from app.ids import new_id
from app.main import create_app
from app.metering.events import UsageEvent
from app.metering.pricing import load_prices
from app.metering.usage_writer import UsageWriter
from app.providers.base import ChatChunk, ErrorKind, ProviderError, Usage
from app.providers.fake import FakeAdapter
from app.settings import get_settings
from tests.test_config import DATA, PRICES

KEY = "sk-stream-test"
BODY = {
    "model": "fast",
    "stream": True,
    "stream_options": {"include_usage": True},
    "messages": [{"role": "user", "content": "hi"}],
}
KEY_ID = new_id()


def _chunks() -> list[ChatChunk]:
    return [
        ChatChunk({"choices": [{"delta": {"content": "a"}}]}),
        ChatChunk({"choices": [{"delta": {"content": "b"}}]}),
        ChatChunk(
            {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 500}},
            Usage(1000, 500),
        ),
    ]


def _as_client(data: dict, r: httpx.Response) -> dict:
    # chunks are sanitised: model is the requested alias, id is ours
    return {"id": f"chatcmpl-{r.headers['x-prism-request-id']}", **data, "model": "fast"}


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(get_settings().redis_url.rsplit("/", 1)[0] + "/15")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


class Env:
    def __init__(
        self, client: httpx.AsyncClient, alpha, beta, writer: UsageWriter, redis: Redis, budget
    ):
        self.client, self.alpha, self.beta, self.writer, self.redis, self.budget = (
            client,
            alpha,
            beta,
            writer,
            redis,
            budget,
        )

    async def post(self) -> httpx.Response:
        r = await self.client.post("/v1/chat/completions", json=BODY)
        await asyncio.gather(*streaming._background)  # finalisers have run
        return r

    def events(self) -> list[UsageEvent]:
        q = self.writer._queue
        return [q.get_nowait() for _ in range(q.qsize())]

    async def spent_nano(self) -> int:
        from datetime import UTC, datetime

        return int(await self.redis.get(self.budget.counter_key(KEY_ID, datetime.now(UTC))) or 0)


@pytest.fixture
async def env(engine: AsyncEngine, redis: Redis) -> AsyncIterator[Env]:
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE virtual_keys"))
        await conn.execute(
            virtual_keys.insert().values(
                id=KEY_ID,
                key_hash=hash_key(KEY),
                key_prefix=KEY[:12],
                team="t",
                monthly_budget_usd=Decimal(5),
                rpm=60,
                allowlist=["fast"],
                cache_enabled=False,
                status="active",
            )
        )
    alpha, beta = FakeAdapter("alpha"), FakeAdapter("beta")
    prices = load_prices(PRICES)
    cfg = load_config(DATA / "gateway.json", prices)
    budget = BudgetTracker(redis, engine)
    app = create_app()
    app.state.pipeline = Pipeline(cfg, prices, {"alpha": alpha, "beta": beta}, budget)
    app.state.auth = Authenticator(engine, redis)
    app.state.limiter = RateLimiter(redis)
    writer = app.state.usage = UsageWriter(engine)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://t",
        headers={"Authorization": f"Bearer {KEY}"},
    ) as c:
        yield Env(c, alpha, beta, writer, redis, budget)


def _data_lines(body: str) -> list[str]:
    return [line[6:] for line in body.split("\n\n") if line.startswith("data: ")]


async def test_chunks_forwarded_in_order_with_headers(env: Env) -> None:
    env.alpha.set_stream(_chunks())
    r = await env.post()
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache" and r.headers["x-accel-buffering"] == "no"
    assert r.headers["x-prism-provider"] == "alpha" and r.headers["x-prism-fallback"] == "false"
    assert "x-prism-cost-usd" not in r.headers and r.headers["x-prism-request-id"]
    lines = _data_lines(r.text)
    assert lines[-1] == "[DONE]"
    assert [json.loads(x) for x in lines[:-1]] == [_as_client(c.data, r) for c in _chunks()]
    assert (
        env.alpha.calls[0].extra
        == {"max_tokens": 2048, "stream_options": {"include_usage": True}}  # fast ceiling default
    )  # stream flag is the adapter's job, not passed through twice


async def test_default_request_forwards_content_without_usage_chunk(env: Env) -> None:
    env.alpha.set_stream(_chunks())
    body = {k: v for k, v in BODY.items() if k != "stream_options"}
    r = await env.client.post("/v1/chat/completions", json=body)
    await asyncio.gather(*streaming._background)
    lines = _data_lines(r.text)
    assert lines[-1] == "[DONE]"
    assert [json.loads(x) for x in lines[:-1]] == [
        _as_client(c.data, r) for c in _chunks()[:2]
    ]  # content unchanged, `model` is the alias
    assert "usage" not in r.text
    assert await env.spent_nano() == 495_000  # stripped from the client, still billed


async def test_usage_settled_and_logged(env: Env) -> None:
    env.alpha.set_stream(_chunks())
    r = await env.post()
    assert await env.spent_nano() == 495_000  # billed: 0.00045 + 10%
    (ev,) = env.events()
    assert (ev.status, ev.stream, ev.prompt_tokens, ev.completion_tokens) == ("ok", True, 1000, 500)
    assert ev.cost_usd == Decimal("0.000495") and ev.provider_cost_usd == Decimal("0.00045")
    assert str(ev.id) == r.headers["x-prism-request-id"]


async def test_failover_before_first_chunk(env: Env) -> None:
    env.alpha.queue(ProviderError(ErrorKind.DOWN, 503, "down"))
    env.beta.set_stream(_chunks())
    r = await env.post()
    assert r.status_code == 200
    assert (r.headers["x-prism-provider"], r.headers["x-prism-fallback"]) == ("beta", "true")
    (ev,) = env.events()
    assert (ev.resolved_provider, ev.fallback, ev.retries) == ("beta", True, 1)


async def test_mid_stream_error_emits_error_event_and_done(env: Env) -> None:
    env.alpha.set_stream(_chunks()[:1], abort_with=ProviderError(ErrorKind.TIMEOUT, None, "idle"))
    r = await env.post()
    assert r.status_code == 200
    lines = _data_lines(r.text)
    assert lines[-1] == "[DONE]" and json.loads(lines[-2])["error"]["type"] == "upstream_error"
    assert env.beta.calls == []  # no splicing onto another provider
    (ev,) = env.events()
    assert ev.status == "stream_aborted" and ev.cost_usd == 0
    assert await env.spent_nano() == 0  # no usage received → not billed


async def test_all_providers_down_before_first_chunk_is_502(env: Env) -> None:
    env.alpha.queue(ProviderError(ErrorKind.DOWN, 503, "x"))
    env.beta.queue(ProviderError(ErrorKind.DOWN, 503, "x"))
    r = await env.client.post("/v1/chat/completions", json=BODY)
    assert r.status_code == 502 and r.json()["error"]["type"] == "upstream_error"
    assert [e.status for e in env.events()] == ["upstream_error"]


async def _relay(usage_in_first: Usage | None = None):
    closed = asyncio.Event()

    async def upstream() -> AsyncIterator[ChatChunk]:
        try:
            for i in range(100):
                yield ChatChunk({"n": i})
                await asyncio.sleep(0)
        finally:
            closed.set()

    chunks = upstream()
    first = await chunks.__anext__()
    if usage_in_first:
        first = ChatChunk(first.data, usage_in_first)
    opened = OpenedStream(Target("alpha", "alpha-small"), False, 0, first, chunks)
    seen: list[tuple[str, str | None, Usage | None]] = []

    async def finalize(status: str, err: str | None, usage: Usage | None) -> None:
        seen.append((status, err, usage))

    return streaming.Relay(opened, finalize, model="fast", response_id="chatcmpl-x"), closed, seen


async def test_client_disconnect_mid_stream_closes_upstream_and_is_logged() -> None:
    relay, closed, seen = await _relay()
    gen = relay.__aiter__()
    await gen.__anext__()
    await gen.aclose()  # what Starlette does when the client goes away
    await asyncio.gather(*streaming._background)
    assert closed.is_set() and seen == [("client_disconnected", None, None)]


async def test_disconnect_before_iteration_still_finalizes_once() -> None:
    relay, closed, seen = await _relay(Usage(7, 8))
    relay.close()  # RelayResponse.__call__ does this when send() is cancelled before the first chunk
    relay.close()
    await asyncio.gather(*streaming._background)
    assert closed.is_set()
    assert seen == [("client_disconnected", None, Usage(7, 8))]  # usage seen so far is still billed


async def test_stream_records_latency_and_ttft(env: Env) -> None:
    env.alpha.set_stream(_chunks())
    await env.post()
    (ev,) = env.events()
    assert ev.ttft_ms is not None and ev.latency_ms is not None
    assert 0 <= ev.ttft_ms <= ev.latency_ms


async def test_stream_failover_records_latency_and_ttft(env: Env) -> None:
    env.alpha.queue(ProviderError(ErrorKind.DOWN, 503, "down"))
    env.beta.set_stream(_chunks())
    await env.post()
    (ev,) = env.events()
    assert ev.fallback and ev.ttft_ms is not None and 0 <= ev.ttft_ms <= ev.latency_ms


async def test_stream_aborted_before_content_has_no_ttft(env: Env) -> None:
    role = ChatChunk({"choices": [{"delta": {"role": "assistant"}}]})
    env.alpha.set_stream([role], abort_with=ProviderError(ErrorKind.TIMEOUT, None, "idle"))
    await env.post()
    (ev,) = env.events()
    assert ev.status == "stream_aborted" and ev.ttft_ms is None and ev.latency_ms >= 0


# --- client-facing sanitising (OpenRouter-shaped extras never reach the client) ---------------

UPSTREAM_MODEL = "alpha-secret-upstream-id"
_USAGE_EXTRA = {
    "prompt_tokens": 1000,
    "completion_tokens": 500,
    "total_tokens": 1500,
    "cost": 0.123,
    "cost_details": {"upstream_inference_cost": 0.1},
    "is_byok": False,
    "prompt_tokens_details": {"cached_tokens": 3, "audio_tokens": 0},
    "completion_tokens_details": {"reasoning_tokens": 7, "image_tokens": 0},
}


def _dirty_chunks() -> list[ChatChunk]:
    def c(delta: dict, finish: str | None = None) -> dict:
        choice = {
            "index": 0,
            "delta": delta,
            "finish_reason": finish,
            "native_finish_reason": "STOP",
        }
        return {
            "id": "gen-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": UPSTREAM_MODEL,
            "provider": "Fireworks",
            "system_fingerprint": "fp",
            "choices": [choice],
        }

    usage_chunk = {
        "id": "gen-1",
        "model": UPSTREAM_MODEL,
        "provider": "Fireworks",
        "choices": [],
        "usage": _USAGE_EXTRA,
    }
    return [
        ChatChunk(c({"role": "assistant", "content": "a", "reasoning": "secret thoughts"})),
        ChatChunk(c({"content": "b"}, "stop")),
        ChatChunk(usage_chunk, Usage(1000, 500)),
    ]


async def test_stream_chunks_are_sanitised_and_billing_unchanged(env: Env) -> None:
    env.alpha.set_stream(_dirty_chunks())
    r = await env.post()
    assert UPSTREAM_MODEL not in r.text and "Fireworks" not in r.text
    for banned in (
        "cost_details",
        "is_byok",
        "native_finish_reason",
        "secret thoughts",
        "image_tokens",
    ):
        assert banned not in r.text
    chunks = [json.loads(x) for x in _data_lines(r.text)[:-1]]
    assert {c["model"] for c in chunks} == {"fast"}
    assert {c.get("id") for c in chunks} == {f"chatcmpl-{r.headers['x-prism-request-id']}"}
    assert [c["choices"][0]["delta"].get("content") for c in chunks[:2]] == ["a", "b"]
    assert chunks[0]["choices"][0]["delta"] == {"role": "assistant", "content": "a"}
    assert chunks[1]["choices"][0]["finish_reason"] == "stop"
    assert chunks[2]["usage"] == {
        "prompt_tokens": 1000,
        "completion_tokens": 500,
        "total_tokens": 1500,
        "prompt_tokens_details": {"cached_tokens": 3},
        "completion_tokens_details": {"reasoning_tokens": 7},
    }
    assert await env.spent_nano() == 495_000  # billed from the full upstream usage, as before
    (ev,) = env.events()
    assert ev.cost_usd == Decimal("0.000495") and ev.resolved_model == "alpha-small"


_TOOL_CALL = {
    "index": 0,
    "id": "call_1",
    "type": "function",
    "function": {"name": "get_weather", "arguments": '{"city":"Pune"}'},
}


async def test_stream_tool_calls_refusal_and_function_call_survive_sanitising(env: Env) -> None:
    def c(delta: dict, finish: str | None = None) -> ChatChunk:
        return ChatChunk(
            {
                "model": UPSTREAM_MODEL,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
        )

    sent = [
        c({"role": "assistant", "tool_calls": [_TOOL_CALL]}),
        c({"function_call": {"name": "f", "arguments": "{}"}}),
        c({"refusal": "no"}, "tool_calls"),
    ]
    env.alpha.set_stream(sent)
    r = await env.post()
    got = [json.loads(x)["choices"][0] for x in _data_lines(r.text)[:-1]]
    assert [g["delta"] for g in got] == [c_.data["choices"][0]["delta"] for c_ in sent]
    assert got[-1]["finish_reason"] == "tool_calls"


async def test_in_band_error_mid_stream_aborts_and_is_never_cached(env: Env) -> None:
    # The adapter turns an in-band error chunk into a ProviderError; the relay treats it like
    # any mid-stream failure.
    env.alpha.set_stream(
        _chunks()[:1], abort_with=ProviderError(ErrorKind.TRANSIENT, 200, "provider stream error")
    )
    r = await env.post()
    lines = _data_lines(r.text)
    assert lines[-1] == "[DONE]" and json.loads(lines[-2])["error"]["type"] == "upstream_error"
    assert "provider stream error" not in r.text
    (ev,) = env.events()
    assert ev.status == "stream_aborted"
