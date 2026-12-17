import asyncio
import json
import math
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import ClassVar

import httpx
import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from structlog.testing import capture_logs

from app.cache.service import CacheHit, CacheService
from app.config import load_config
from app.db import EMBEDDING_DIM, virtual_keys
from app.gateway import streaming
from app.gateway.auth import Authenticator, VirtualKey, hash_key
from app.gateway.budget import BudgetTracker
from app.gateway.pipeline import Pipeline
from app.gateway.ratelimit import RateLimiter
from app.ids import new_id
from app.main import create_app
from app.metering.events import RequestTrace
from app.metering.pricing import load_prices
from app.metering.usage_writer import UsageWriter
from app.providers.base import ChatChunk, ChatRequest, ErrorKind, ProviderError, Usage
from app.providers.fake import FakeAdapter
from app.settings import get_settings
from tests.test_config import DATA, PRICES

KEY_A, KEY_B = "prism-sk-test-cache-a", "prism-sk-test-cache-b"


PROMPT = "How do I reset my password?"
PARAPHRASE = "What are the steps to reset my password?"


def vec(x: float, y: float = 0.0) -> list[float]:
    n = math.hypot(x, y)
    return [x / n, y / n] + [0.0] * (EMBEDDING_DIM - 2)


class StubEmbedder:
    """Deterministic vectors: paraphrases are close (cos ~0.995), the other prompt is far."""

    VECTORS: ClassVar[dict[str, list[float]]] = {
        "How do I reset my password?": vec(1, 0),
        "What are the steps to reset my password?": vec(1, 0.1),
        "Compare TCP and UDP": vec(0, 1),
        "Refund order #123": vec(1, 0),
        "Refund order #456": vec(1, 0),
    }

    async def embed(self, text: str) -> list[float] | None:
        return self.VECTORS.get(text)


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r = Redis.from_url(get_settings().redis_url.rsplit("/", 1)[0] + "/15")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest.fixture
async def env(
    engine: AsyncEngine, redis: Redis
) -> AsyncIterator[tuple[httpx.AsyncClient, FakeAdapter]]:
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE virtual_keys, cache_entries"))
        for raw in (KEY_A, KEY_B):
            await conn.execute(
                virtual_keys.insert().values(
                    id=new_id(),
                    key_hash=hash_key(raw),
                    key_prefix=raw[:12],
                    team=raw[-1],
                    monthly_budget_usd=Decimal(5),
                    rpm=600,
                    allowlist=["fast"],
                    cache_enabled=True,
                    cache_threshold=Decimal("0.9"),
                    status="active",
                )
            )
    alpha = FakeAdapter("alpha")
    prices = load_prices(PRICES)
    cfg = load_config(DATA / "gateway.json", prices).model_copy(
        update={"cache_threshold_overrides": {}}
    )
    app = create_app()
    app.state.cache = CacheService(engine)
    app.state.pipeline = Pipeline(
        cfg,
        prices,
        {"alpha": alpha},
        BudgetTracker(redis, engine),
        cache=app.state.cache,
        embedder=StubEmbedder(),  # type: ignore[arg-type]
    )
    app.state.auth = Authenticator(engine, redis)
    app.state.limiter = RateLimiter(redis)
    app.state.usage = UsageWriter(engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c, alpha


def ask(c: httpx.AsyncClient, prompt: str, key: str = KEY_A, **extra: object) -> object:
    body = {"model": "fast", "messages": [{"role": "user", "content": prompt}], **extra}
    return c.post("/v1/chat/completions", json=body, headers={"Authorization": f"Bearer {key}"})


async def test_paraphrase_hits_with_zero_cost(env: tuple[httpx.AsyncClient, FakeAdapter]) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok(prompt=10, completion=5))
    first = await ask(c, "How do I reset my password?")
    hit = await ask(c, "What are the steps to reset my password?")
    assert first.headers["x-prism-cache"] == "miss"
    assert hit.headers["x-prism-cache"] == "hit"
    assert hit.headers["x-prism-cost-usd"] == "0"
    assert hit.json()["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    assert hit.json()["choices"][0]["message"] == first.json()["choices"][0]["message"]


async def test_unrelated_prompt_misses(env: tuple[httpx.AsyncClient, FakeAdapter]) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok(), FakeAdapter.ok())
    await ask(c, "How do I reset my password?")
    other = await ask(c, "Compare TCP and UDP")
    assert other.headers["x-prism-cache"] == "miss"


async def test_isolated_between_keys(env: tuple[httpx.AsyncClient, FakeAdapter]) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok(), FakeAdapter.ok())
    await ask(c, "How do I reset my password?", KEY_A)
    other = await ask(c, "How do I reset my password?", KEY_B)
    assert other.headers["x-prism-cache"] == "miss"


async def test_guard_mismatch_misses(env: tuple[httpx.AsyncClient, FakeAdapter]) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok(), FakeAdapter.ok())
    await ask(c, "Refund order #123")  # identical vectors, different identifiers
    other = await ask(c, "Refund order #456")
    assert other.headers["x-prism-cache"] == "miss"


async def test_uncacheable_requests_never_hit(env: tuple[httpx.AsyncClient, FakeAdapter]) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok(), FakeAdapter.ok())
    await ask(c, "How do I reset my password?", temperature=0.9)
    again = await ask(c, "How do I reset my password?", temperature=0.9)
    assert again.headers["x-prism-cache"] == "miss"


async def test_expired_entry_misses(
    env: tuple[httpx.AsyncClient, FakeAdapter], engine: AsyncEngine
) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok())
    await ask(c, "How do I reset my password?")
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT key_id, alias, sys_hash, guard_hash FROM cache_entries")
            )
        ).one()
    service = CacheService(engine)
    args = (row.key_id, row.alias, row.sys_hash, row.guard_hash, vec(1, 0), 0.9)
    assert await service.lookup(*args) is not None
    later = datetime.now(UTC) + timedelta(hours=25)
    assert await service.lookup(*args, now=later) is None


LONG = "  Step one: open settings.\nStep two:   click reset, then follow the emailed link.  "


def _sse(resp: httpx.Response) -> tuple[list[dict], str]:
    lines = [ln for ln in resp.text.split("\n\n") if ln]
    return [json.loads(ln[6:]) for ln in lines[:-1]], lines[-1]


async def test_streaming_hit_replays_word_groups(
    env: tuple[httpx.AsyncClient, FakeAdapter],
) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok(LONG, prompt=10, completion=5))
    first = await ask(c, PROMPT)
    resp = await ask(c, PARAPHRASE, stream=True)
    assert resp.headers["x-prism-cache"] == "hit" and resp.headers["x-prism-fallback"] == "false"
    assert resp.headers["x-prism-provider"] == first.headers["x-prism-provider"]
    chunks, done = _sse(resp)
    assert done == "data: [DONE]"
    deltas = [ch["choices"][0]["delta"] for ch in chunks]
    assert deltas[0] == {"role": "assistant", "content": ""}
    assert deltas[-1] == {} and chunks[-1]["choices"][0]["finish_reason"] == "stop"
    body = deltas[1:-1]
    assert all(set(d) == {"content"} for d in body)
    sizes = [len(d["content"].split()) for d in body]
    assert sizes == [4, 4, 4, 1]  # 13 words in groups of 4
    assert "".join(d["content"] for d in body) == LONG  # joins back exactly
    assert all(ch["choices"][0]["finish_reason"] is None for ch in chunks[:-1])
    assert len({(ch["id"], ch["created"], ch["model"]) for ch in chunks}) == 1
    assert all("usage" not in ch for ch in chunks)  # not asked for


async def test_streaming_hit_usage_chunk_only_when_requested(
    env: tuple[httpx.AsyncClient, FakeAdapter],
) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok(LONG))
    await ask(c, PROMPT)
    resp = await ask(c, PARAPHRASE, stream=True, stream_options={"include_usage": True})
    chunks, done = _sse(resp)
    assert done == "data: [DONE]" and resp.headers["x-prism-cache"] == "hit"
    assert chunks[-2]["choices"][0]["finish_reason"] == "stop"
    assert chunks[-1]["choices"] == []
    assert chunks[-1]["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    assert sum("usage" in ch for ch in chunks) == 1


async def test_cache_hit_served_when_budget_is_exhausted(
    env: tuple[httpx.AsyncClient, FakeAdapter], engine: AsyncEngine, redis: Redis
) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok(prompt=10, completion=5))
    assert (await ask(c, "How do I reset my password?")).headers["x-prism-cache"] == "miss"
    async with engine.connect() as conn:
        key_id = (
            await conn.execute(text("SELECT id FROM virtual_keys WHERE team = 'a'"))
        ).scalar_one()
    budget = BudgetTracker(redis, engine)
    await redis.set(
        budget.counter_key(key_id, datetime.now(UTC)), 10 * 10**9
    )  # $10 > the $5 budget
    miss = await ask(c, "Explain how TCP congestion control works in detail.")
    assert miss.status_code == 402 and miss.json()["error"]["code"] == "budget_exceeded"
    hit = await ask(c, "What are the steps to reset my password?")
    assert hit.status_code == 200 and hit.headers["x-prism-cache"] == "hit"
    assert hit.headers["x-prism-cost-usd"] == "0"


def _multimodal(text: str, url: str) -> list[dict]:
    return [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": url}},
            ],
        }
    ]


async def test_multimodal_message_passes_through_and_skips_cache(
    env: tuple[httpx.AsyncClient, FakeAdapter],
) -> None:
    c, alpha = env
    prompt = "How do I reset my password?"
    headers = {"Authorization": f"Bearer {KEY_A}"}
    sent = _multimodal(prompt, "https://example.com/a.png")
    first = await c.post(
        "/v1/chat/completions", json={"model": "fast", "messages": sent}, headers=headers
    )
    other = await c.post(
        "/v1/chat/completions",
        json={"model": "fast", "messages": _multimodal(prompt, "https://example.com/b.png")},
        headers=headers,
    )
    assert first.status_code == other.status_code == 200
    assert alpha.calls[0].messages == sent  # content array reaches the provider unchanged
    assert first.headers["x-prism-cache"] == other.headers["x-prism-cache"] == "miss"
    assert len(alpha.calls) == 2  # same text, different image: never served from cache
    plain = await ask(c, prompt)
    assert plain.headers["x-prism-cache"] == "miss"  # nothing was stored for the image requests


REFUSAL = "I'm sorry, but I can't help with that."


async def test_refusal_is_not_cached(env: tuple[httpx.AsyncClient, FakeAdapter]) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok(REFUSAL), FakeAdapter.ok("an answer"))
    first = await ask(c, "How do I reset my password?")  # KEY_A: smart not allowed, no escalation
    second = await ask(c, "How do I reset my password?")
    assert first.json()["choices"][0]["message"]["content"] == REFUSAL
    assert second.headers["x-prism-cache"] == "miss"
    assert second.json()["choices"][0]["message"]["content"] == "an answer"


async def test_escalated_answer_is_cached(
    env: tuple[httpx.AsyncClient, FakeAdapter], engine: AsyncEngine
) -> None:
    c, alpha = env
    raw = "prism-sk-test-cache-esc"
    async with engine.begin() as conn:
        await conn.execute(
            virtual_keys.insert().values(
                id=new_id(),
                key_hash=hash_key(raw),
                key_prefix=raw[:12],
                team="esc",
                monthly_budget_usd=Decimal(5),
                rpm=600,
                allowlist=["fast", "smart"],
                cache_enabled=True,
                cache_threshold=Decimal("0.9"),
                status="active",
            )
        )
    alpha.queue(FakeAdapter.ok(REFUSAL), FakeAdapter.ok("the smart answer"))
    first = await ask(c, "How do I reset my password?", key=raw)
    assert first.headers["x-prism-escalated"] == "true"
    again = await ask(c, "What are the steps to reset my password?", key=raw)
    assert again.headers["x-prism-cache"] == "hit"
    assert again.json()["choices"][0]["message"]["content"] == "the smart answer"
    assert len(alpha.calls) == 2


async def test_purge_refusals_deletes_only_refusals(
    env: tuple[httpx.AsyncClient, FakeAdapter], engine: AsyncEngine
) -> None:
    from app.cli import purge_refusals

    c, alpha = env
    alpha.queue(FakeAdapter.ok("fine"))
    await ask(c, "Compare TCP and UDP")
    service = CacheService(engine)
    async with engine.connect() as conn:
        key_id = (await conn.execute(text("SELECT id FROM virtual_keys LIMIT 1"))).scalar_one()
    await service.store(
        key_id,
        "fast",
        "s",
        "g",
        vec(1, 1),
        "old",
        {"role": "assistant", "content": REFUSAL},
        "m",
        "alpha",
    )
    assert await purge_refusals(engine) == 1
    assert await purge_refusals(engine) == 0
    async with engine.connect() as conn:
        left = (await conn.execute(text("SELECT count(*) FROM cache_entries"))).scalar_one()
    assert left == 1


# --- streamed misses are cached -------------------------------------------------------------


def _stream_chunks(
    text: str = "Use the reset link.", finish: str | None = "stop", delta_extra: dict | None = None
) -> list[ChatChunk]:
    chunks = [
        ChatChunk({"model": "alpha-small", "choices": [{"index": 0, "delta": {"content": part}}]})
        for part in (text[:5], text[5:])
    ]
    if delta_extra is not None:
        chunks.insert(1, ChatChunk({"choices": [{"index": 0, "delta": delta_extra}]}))
    if finish is not None:
        chunks.append(ChatChunk({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}))
    usage = {"prompt_tokens": 10, "completion_tokens": 5}
    chunks.append(ChatChunk({"choices": [], "usage": usage}, Usage(10, 5)))
    return chunks


async def _settle() -> None:
    await asyncio.gather(*streaming._background)


async def _entries(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT count(*) FROM cache_entries"))).scalar_one()


async def test_streamed_miss_then_non_stream_hit(
    env: tuple[httpx.AsyncClient, FakeAdapter],
) -> None:
    c, alpha = env
    alpha.set_stream(_stream_chunks())
    first = await ask(c, PROMPT, stream=True)
    await _settle()
    assert first.headers["x-prism-cache"] == "miss"
    hit = await ask(c, PARAPHRASE)
    assert hit.headers["x-prism-cache"] == "hit"
    assert hit.json()["choices"][0]["message"]["content"] == "Use the reset link."
    assert len(alpha.calls) == 1


async def test_streamed_miss_then_streamed_hit(env: tuple[httpx.AsyncClient, FakeAdapter]) -> None:
    c, alpha = env
    alpha.set_stream(_stream_chunks())
    await ask(c, PROMPT, stream=True)
    await _settle()
    hit = await ask(c, PARAPHRASE, stream=True)
    assert hit.headers["x-prism-cache"] == "hit"
    assert "Use the reset link." in hit.text and len(alpha.calls) == 1


@pytest.mark.parametrize(
    ("chunks", "abort"),
    [
        (_stream_chunks(finish="length"), None),
        (_stream_chunks(finish=None), None),
        (_stream_chunks(finish="tool_calls"), None),
        (_stream_chunks(delta_extra={"tool_calls": [{"index": 0}]}), None),
        (_stream_chunks("I'm sorry, but I can't help with that."), None),
        (_stream_chunks()[:3], ProviderError(ErrorKind.TIMEOUT, None, "idle")),
    ],
    ids=["length", "no-finish", "tool_calls-finish", "tool-delta", "refusal", "aborted"],
)
async def test_streamed_miss_not_stored(
    env: tuple[httpx.AsyncClient, FakeAdapter],
    engine: AsyncEngine,
    chunks: list[ChatChunk],
    abort: ProviderError | None,
) -> None:
    c, alpha = env
    alpha.set_stream(chunks, abort_with=abort)
    await ask(c, PROMPT, stream=True)
    await _settle()
    assert await _entries(engine) == 0


async def test_client_disconnect_never_stores(
    env: tuple[httpx.AsyncClient, FakeAdapter], engine: AsyncEngine
) -> None:
    c, alpha = env
    alpha.set_stream(_stream_chunks())
    pipeline: Pipeline = c._transport.app.state.pipeline  # type: ignore[attr-defined]
    async with engine.connect() as conn:
        key_id = (
            await conn.execute(text("SELECT id FROM virtual_keys WHERE team = 'a'"))
        ).scalar_one()
    key = VirtualKey(
        id=key_id,
        team="a",
        monthly_budget_usd=Decimal(5),
        rpm=600,
        tpm=None,
        allowlist=("fast",),
        cache_enabled=True,
        cache_threshold=Decimal("0.9"),
        status="active",
    )
    req = ChatRequest("fast", [{"role": "user", "content": PROMPT}], {"stream": True})
    plan = await pipeline.stream("fast", req, key, RequestTrace("fast", True), lambda s, e: None)
    gen = plan.body.__aiter__()
    for _ in range(4):  # content, content, finish=stop, [DONE]: the client leaves at the very end
        await gen.__anext__()
    await gen.aclose()  # the client went away before receiving the end of the stream
    await _settle()
    assert await _entries(engine) == 0


async def test_usage_chunk_stripped_unless_requested(
    env: tuple[httpx.AsyncClient, FakeAdapter],
) -> None:
    c, alpha = env
    alpha.set_stream(_stream_chunks())
    plain = await ask(c, "Compare TCP and UDP", stream=True)
    asked = await ask(c, PROMPT, stream=True, stream_options={"include_usage": True})
    assert "prompt_tokens" not in plain.text and '"usage"' not in plain.text
    assert '"prompt_tokens":10' in asked.text


async def test_streaming_hit_with_empty_text_has_no_content_chunks() -> None:
    hit = CacheHit({"role": "assistant", "content": ""}, "alpha-small", "alpha")
    chunks = Pipeline._hit_chunks(hit, RequestTrace("fast", True), "fast")
    assert [c["choices"][0]["delta"] for c in chunks] == [{"role": "assistant", "content": ""}, {}]


@pytest.mark.parametrize("bad", ["false", "true", 1, 0, [], "yes"])
async def test_include_usage_must_be_boolean(
    env: tuple[httpx.AsyncClient, FakeAdapter], bad: object
) -> None:
    c, alpha = env
    resp = await ask(c, PROMPT, stream=True, stream_options={"include_usage": bad})
    assert resp.status_code == 400 and resp.json()["error"]["type"] == "invalid_request_error"
    assert alpha.calls == []  # rejected before any upstream call


async def test_stream_options_must_be_object(env: tuple[httpx.AsyncClient, FakeAdapter]) -> None:
    c, alpha = env
    resp = await ask(c, PROMPT, stream=True, stream_options="include_usage")
    assert resp.status_code == 400 and alpha.calls == []


async def test_cache_hit_records_latency_and_stream_hit_ttft(
    env: tuple[httpx.AsyncClient, FakeAdapter],
) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok(LONG, prompt=10, completion=5))
    await ask(c, PROMPT)
    await ask(c, PARAPHRASE)
    await ask(c, PARAPHRASE, stream=True)
    await _settle()
    q = c._transport.app.state.usage._queue  # type: ignore[attr-defined]
    _miss, hit, stream_hit = [q.get_nowait() for _ in range(q.qsize())]
    assert hit.status == stream_hit.status == "cache_hit"
    assert hit.latency_ms >= 0 and hit.ttft_ms is None
    assert stream_hit.ttft_ms is not None and 0 <= stream_hit.ttft_ms <= stream_hit.latency_ms


def _response(finish: str | None = "stop", content: str = "A real answer.", **message: object):
    r = FakeAdapter.ok(content, prompt=10, completion=5)
    choice = r.body["choices"][0]
    choice["finish_reason"] = finish
    choice["message"].update(message)
    return r


def _multi_choice():
    r = _response()
    r.body["choices"].append({**r.body["choices"][0], "index": 1})
    return r


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (_response("length"), "finish_length"),
        (_response("content_filter"), "finish_other"),
        (_response(None), "finish_other"),
        (_response("tool_calls", tool_calls=[{"id": "1"}]), "tool_calls"),
        (_response("stop", tool_calls=[{"id": "1"}]), "tool_calls"),
        (_multi_choice(), "multi_choice"),
        (_response("stop", "I'm sorry, but I can't help with that."), "refusal"),
    ],
)
async def test_non_stream_unstorable_responses_skip_with_reason(
    env: tuple[httpx.AsyncClient, FakeAdapter], engine: AsyncEngine, response, reason: str
) -> None:
    c, alpha = env
    alpha.queue(response)
    with capture_logs() as logs:
        r = await ask(c, PROMPT)
    assert r.headers["x-prism-cache"] == "miss"
    assert r.headers["x-prism-cache-store"] == f"skipped:{reason}"
    assert [e["reason"] for e in logs if e["event"] == "cache_store_skipped"] == [reason]
    assert await _entries(engine) == 0
    again = await ask(c, PROMPT)  # the identical request is not served from cache
    assert again.headers["x-prism-cache"] == "miss"


async def test_non_stream_stop_is_stored_and_hit_has_no_store_header(
    env: tuple[httpx.AsyncClient, FakeAdapter], engine: AsyncEngine
) -> None:
    c, alpha = env
    alpha.queue(_response("stop"))
    with capture_logs() as logs:
        miss = await ask(c, PROMPT)
    assert miss.headers["x-prism-cache-store"] == "stored"
    assert not [e for e in logs if e["event"] == "cache_store_skipped"]
    assert await _entries(engine) == 1
    hit = await ask(c, PROMPT)
    assert hit.headers["x-prism-cache"] == "hit" and "x-prism-cache-store" not in hit.headers


async def test_stream_miss_header_is_deferred_and_reason_logged(
    env: tuple[httpx.AsyncClient, FakeAdapter], engine: AsyncEngine
) -> None:
    c, alpha = env
    alpha.set_stream(_stream_chunks(finish="length"))
    with capture_logs() as logs:
        r = await ask(c, PROMPT, stream=True)
        await _settle()
    assert r.headers["x-prism-cache"] == "miss" and r.headers["x-prism-cache-store"] == "deferred"
    assert [e["reason"] for e in logs if e["event"] == "cache_store_skipped"] == ["finish_length"]
    assert await _entries(engine) == 0


@pytest.mark.parametrize(
    ("chunks", "abort", "reason"),
    [
        (_stream_chunks(delta_extra={"tool_calls": [{"index": 0}]}), None, "tool_calls"),
        (_stream_chunks(finish="content_filter"), None, "finish_other"),
        (_stream_chunks("I'm sorry, but I can't help with that."), None, "refusal"),
        (
            _stream_chunks()[:1],
            ProviderError(ErrorKind.TIMEOUT, None, "idle"),
            "stream_incomplete",
        ),
    ],
)
async def test_stream_skip_reasons_are_logged(
    env: tuple[httpx.AsyncClient, FakeAdapter], chunks, abort, reason: str
) -> None:
    c, alpha = env
    alpha.set_stream(chunks, abort_with=abort)
    with capture_logs() as logs:
        await ask(c, PROMPT, stream=True)
        await _settle()
    assert [e["reason"] for e in logs if e["event"] == "cache_store_skipped"] == [reason]


async def test_stream_and_non_stream_both_use_the_shared_check(
    env: tuple[httpx.AsyncClient, FakeAdapter], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.gateway import pipeline as pipeline_module

    c, alpha = env
    seen: list[dict] = []
    real = pipeline_module.store_skip_reason

    def spy(body: dict) -> str | None:
        seen.append(body)
        return real(body)

    monkeypatch.setattr(pipeline_module, "store_skip_reason", spy)
    alpha.queue(_response("stop"))
    await ask(c, PROMPT)
    assert len(seen) == 1
    alpha.set_stream(_stream_chunks())
    await ask(c, "Compare TCP and UDP", stream=True)
    await _settle()
    assert len(seen) == 2


async def _force_finish(engine: AsyncEngine, finish: str | None) -> None:
    """Rewrite the stored finish_reason (the pipeline itself only ever stores "stop")."""
    sql = (
        "UPDATE cache_entries SET response = response - 'finish_reason'"
        if finish is None
        else f"UPDATE cache_entries SET response = jsonb_set(response, '{{finish_reason}}', '\"{finish}\"')"
    )
    async with engine.begin() as conn:
        await conn.execute(text(sql))


async def test_hit_returns_stored_finish_reason_non_stream_and_stream(
    env: tuple[httpx.AsyncClient, FakeAdapter], engine: AsyncEngine
) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok(LONG, prompt=10, completion=5))
    await ask(c, PROMPT)
    async with engine.connect() as conn:
        stored = (await conn.execute(text("SELECT response FROM cache_entries"))).scalar_one()
    assert stored["finish_reason"] == "stop"  # new entries keep it
    await _force_finish(engine, "length")
    plain = await ask(c, PARAPHRASE)
    assert plain.headers["x-prism-cache"] == "hit"
    assert plain.json()["choices"][0]["finish_reason"] == "length"
    chunks, _ = _sse(await ask(c, PARAPHRASE, stream=True))
    assert chunks[-1]["choices"][0]["finish_reason"] == "length"
    assert all(ch["choices"][0]["finish_reason"] is None for ch in chunks[:-1])


async def test_hit_on_entry_without_finish_reason_defaults_to_stop(
    env: tuple[httpx.AsyncClient, FakeAdapter], engine: AsyncEngine
) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok(LONG, prompt=10, completion=5))
    await ask(c, PROMPT)
    await _force_finish(engine, None)
    hit = await ask(c, PARAPHRASE)
    assert hit.headers["x-prism-cache"] == "hit"
    assert hit.json()["choices"][0]["finish_reason"] == "stop"
    chunks, _ = _sse(await ask(c, PARAPHRASE, stream=True))
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


async def test_purge_cache_dry_run_then_apply_scoped_to_key(
    env: tuple[httpx.AsyncClient, FakeAdapter], engine: AsyncEngine
) -> None:
    from app.cli import purge_cache

    c, alpha = env
    alpha.queue(FakeAdapter.ok("one"), FakeAdapter.ok("two"))
    await ask(c, PROMPT, key=KEY_A)
    await ask(c, "Compare TCP and UDP", key=KEY_B)
    async with engine.connect() as conn:
        key_a = (
            await conn.execute(text("SELECT id FROM virtual_keys WHERE team = 'a'"))
        ).scalar_one()
    assert await purge_cache(engine) == 2  # dry run counts, deletes nothing
    assert await purge_cache(engine, key_a) == 1
    assert await _entries(engine) == 2
    assert await purge_cache(engine, key_a, apply=True) == 1
    assert await _entries(engine) == 1  # key B's entry survives
    assert await purge_cache(engine, apply=True) == 1
    assert await _entries(engine) == 0


async def test_cache_hits_are_sanitised_on_both_paths(
    env: tuple[httpx.AsyncClient, FakeAdapter],
) -> None:
    c, alpha = env
    dirty = FakeAdapter.ok(LONG, prompt=10, completion=5)
    dirty.body.update(model="alpha-secret-upstream-id", provider="Fireworks")
    dirty.body["choices"][0]["native_finish_reason"] = "STOP"
    dirty.body["choices"][0]["message"]["reasoning"] = "secret thoughts"
    dirty.body["usage"]["cost"] = 0.1
    alpha.queue(dirty)
    await ask(c, PROMPT)
    plain = await ask(c, PARAPHRASE)
    assert plain.headers["x-prism-cache"] == "hit"
    body = plain.json()
    assert body["model"] == "fast" and set(body["choices"][0]["message"]) == {"role", "content"}
    assert set(body["choices"][0]) == {"index", "message", "finish_reason"}
    assert body["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    streamed = await ask(c, PARAPHRASE, stream=True, stream_options={"include_usage": True})
    for leak in ("alpha-secret-upstream-id", "Fireworks", "secret thoughts", "native_finish"):
        assert leak not in plain.text + streamed.text
    chunks, _ = _sse(streamed)
    assert {ch["model"] for ch in chunks} == {"fast"}
    text = "".join(ch["choices"][0]["delta"].get("content", "") for ch in chunks if ch["choices"])
    assert text == LONG


async def test_cached_escalated_answer_reports_smart_on_hits_and_ids_are_ours(
    env: tuple[httpx.AsyncClient, FakeAdapter], engine: AsyncEngine
) -> None:
    c, alpha = env
    raw = "prism-sk-test-cache-esc2"
    async with engine.begin() as conn:
        await conn.execute(
            virtual_keys.insert().values(
                id=new_id(),
                key_hash=hash_key(raw),
                key_prefix=raw[:12],
                team="esc2",
                monthly_budget_usd=Decimal(5),
                rpm=600,
                allowlist=["fast", "smart"],
                cache_enabled=True,
                cache_threshold=Decimal("0.9"),
                status="active",
            )
        )
    alpha.queue(FakeAdapter.ok(REFUSAL), FakeAdapter.ok("the smart answer"))
    first = await ask(c, PROMPT, key=raw)
    assert first.json()["model"] == "smart"
    hit = await ask(c, PARAPHRASE, key=raw)
    assert hit.headers["x-prism-cache"] == "hit"
    assert hit.json()["model"] == "smart"  # not "fast"
    assert hit.json()["id"] == f"chatcmpl-{hit.headers['x-prism-request-id']}"
    streamed = await ask(c, PARAPHRASE, key=raw, stream=True)
    chunks, _ = _sse(streamed)
    assert {ch["model"] for ch in chunks} == {"smart"}
    assert {ch["id"] for ch in chunks} == {f"chatcmpl-{streamed.headers['x-prism-request-id']}"}
