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

from app.cache.service import CacheService
from app.config import load_config
from app.db import EMBEDDING_DIM, virtual_keys
from app.gateway.auth import Authenticator, hash_key
from app.gateway.budget import BudgetTracker
from app.gateway.pipeline import Pipeline
from app.gateway.ratelimit import RateLimiter
from app.ids import new_id
from app.main import create_app
from app.metering.pricing import load_prices
from app.metering.usage_writer import UsageWriter
from app.providers.fake import FakeAdapter
from app.settings import get_settings
from tests.test_config import DATA, PRICES

KEY_A, KEY_B = "prism-sk-test-cache-a", "prism-sk-test-cache-b"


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


async def test_streaming_hit_is_one_chunk_then_done(
    env: tuple[httpx.AsyncClient, FakeAdapter],
) -> None:
    c, alpha = env
    alpha.queue(FakeAdapter.ok())
    await ask(c, "How do I reset my password?")
    resp = await ask(c, "What are the steps to reset my password?", stream=True)
    assert resp.headers["x-prism-cache"] == "hit"
    lines = [ln for ln in resp.text.split("\n\n") if ln]
    assert lines[-1] == "data: [DONE]"
    chunks = [json.loads(ln[6:]) for ln in lines[:-1]]
    assert len(chunks) == 2
    assert chunks[0]["choices"][0]["delta"]["content"]
    assert chunks[1]["choices"][0]["finish_reason"] == "stop"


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
