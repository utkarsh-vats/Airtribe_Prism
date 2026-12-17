# ruff: noqa: F811  (fixtures are imported from test_chat_api and re-declared as test arguments)
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import virtual_keys
from app.metering.pricing import load_prices
from app.money import billed_usd, format_usd
from app.providers.base import ErrorKind, ProviderError
from app.providers.fake import FakeAdapter
from tests.test_chat_api import (  # noqa: F401  (fixtures)
    BODY,
    GOOD,
    NARROW,
    _row,
    alpha,
    beta,
    client,
    redis,
    seeded,
)
from tests.test_config import PRICES

REFUSAL = "I'm sorry, but I can't help with that."


def _billed(model: str, prompt: int, completion: int) -> Decimal:
    p = load_prices(PRICES)[model]
    return billed_usd(prompt, completion, p.input_per_1m, p.output_per_1m, Decimal(10))[1]


def _events(client: httpx.AsyncClient) -> list[Any]:
    q = client._transport.app.state.usage._queue  # type: ignore[attr-defined]
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


async def test_refusal_escalates_to_smart_and_bills_both(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    alpha.queue(
        FakeAdapter.ok(REFUSAL, prompt=1000, completion=20),
        FakeAdapter.ok("a full answer", prompt=1000, completion=400),
    )
    r = await client.post("/v1/chat/completions", json=BODY)
    assert r.status_code == 200
    assert r.json()["choices"][0]["message"]["content"] == "a full answer"
    assert r.headers["x-prism-escalated"] == "true"
    assert [c.model for c in alpha.calls] == ["alpha-small", "alpha-large"]
    expected = _billed("alpha-small", 1000, 20) + _billed("alpha-large", 1000, 400)
    assert r.headers["x-prism-cost-usd"] == format_usd(expected)
    (event,) = _events(client)
    assert event.escalated is True and event.route_reason == "escalated: refusal"
    assert event.cost_usd == expected and event.resolved_model == "alpha-large"
    assert (event.prompt_tokens, event.completion_tokens) == (2000, 420)


async def test_refusal_returned_unchanged_when_smart_not_allowed(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    alpha.queue(FakeAdapter.ok(REFUSAL))
    r = await client.post(
        "/v1/chat/completions", json=BODY, headers={"Authorization": f"Bearer {NARROW}"}
    )
    assert r.json()["choices"][0]["message"]["content"] == REFUSAL
    assert "x-prism-escalated" not in r.headers and len(alpha.calls) == 1
    (event,) = _events(client)
    assert event.escalated is False


async def test_refusal_returned_unchanged_when_budget_exhausted(
    client: httpx.AsyncClient, alpha: FakeAdapter, engine: AsyncEngine
) -> None:
    tiny = "prism-sk-test-tiny"
    row = _row(tiny, ["fast", "smart"])
    row.update(team="tiny", monthly_budget_usd=Decimal("0.0000001"))
    async with engine.begin() as conn:
        await conn.execute(virtual_keys.insert().values(row))
    alpha.queue(FakeAdapter.ok(REFUSAL, prompt=1000, completion=20))
    r = await client.post(
        "/v1/chat/completions", json=BODY, headers={"Authorization": f"Bearer {tiny}"}
    )
    assert r.status_code == 200 and "x-prism-escalated" not in r.headers
    assert r.json()["choices"][0]["message"]["content"] == REFUSAL
    assert len(alpha.calls) == 1  # the first attempt exhausted the budget; no second call
    (event,) = _events(client)
    assert event.escalated is False and event.cost_usd == _billed("alpha-small", 1000, 20)


async def test_refusal_returned_unchanged_when_smart_fails(
    client: httpx.AsyncClient, alpha: FakeAdapter, beta: FakeAdapter
) -> None:
    down = ProviderError(ErrorKind.DOWN, None, "down")
    alpha.queue(FakeAdapter.ok(REFUSAL, prompt=1000, completion=20), down)
    beta.queue(down)
    r = await client.post("/v1/chat/completions", json=BODY)
    assert r.status_code == 200 and "x-prism-escalated" not in r.headers
    assert r.json()["choices"][0]["message"]["content"] == REFUSAL
    (event,) = _events(client)
    assert event.escalated is False and (event.fallback, event.retries) == (False, 0)
    assert event.resolved_provider == "alpha"
    assert event.resolved_model == "alpha-small" and event.cost_usd == _billed(
        "alpha-small", 1000, 20
    )


async def test_smart_refusal_and_normal_answers_are_not_escalated(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    alpha.queue(FakeAdapter.ok(REFUSAL))
    r = await client.post("/v1/chat/completions", json={**BODY, "model": "smart"})
    assert "x-prism-escalated" not in r.headers and len(alpha.calls) == 1
    r = await client.post("/v1/chat/completions", json=BODY)  # fast, ordinary reply
    assert "x-prism-escalated" not in r.headers and len(alpha.calls) == 2


@pytest.mark.parametrize(
    "content,refused",
    [
        ("I'm sorry, but I can't help with that.", True),
        ("I cannot help with that request.", True),
        ("Sorry, I can't do that.", True),
        ("Sure! I can help. I'm sorry for the delay.", False),
        ("", False),
    ],
)
def test_is_refusal(content: str, refused: bool) -> None:
    from app.gateway.escalation import is_refusal

    assert is_refusal({"choices": [{"message": {"content": content}}]}) is refused
    assert is_refusal({}) is False


async def test_stream_is_never_escalated(client: httpx.AsyncClient, alpha: FakeAdapter) -> None:
    from app.providers.base import ChatChunk

    assert GOOD  # streams cannot escalate after the first byte: the refusal passes through
    alpha.set_stream(
        [
            ChatChunk({"choices": [{"index": 0, "delta": {"content": REFUSAL}}]}, None),
            ChatChunk({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}, None),
        ]
    )
    r = await client.post("/v1/chat/completions", json={**BODY, "stream": True})
    assert r.status_code == 200 and "x-prism-escalated" not in r.headers
    assert len(alpha.calls) == 1


async def test_escalation_headers_and_log_for_auto(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    from app.router.classify import Classifier
    from app.router.knn import Knn

    class _NoEmbedder:
        async def embed(self, text: str) -> list[float] | None:
            return None

    client._transport.app.state.pipeline.classifier = Classifier(_NoEmbedder(), Knn([], []))  # type: ignore[attr-defined,arg-type]
    alpha.queue(FakeAdapter.ok(REFUSAL), FakeAdapter.ok("full answer"))
    r = await client.post(
        "/v1/chat/completions",
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": "What is the capital of France?"}],
        },
    )
    assert r.headers["x-prism-route"] == "smart" and r.headers["x-prism-escalated"] == "true"
    (event,) = _events(client)
    reason = event.route_reason
    assert reason is not None and reason.endswith(" → escalated: refusal")
    assert len(reason) > len(" → escalated: refusal")  # the auto reason is kept in front
    assert event.upstream_ms is not None


async def test_escalated_upstream_ms_sums_both_attempts(
    client: httpx.AsyncClient, alpha: FakeAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    ticks = iter(range(1000))  # pipeline-only clock: each attempt reads it twice, 100 ms apart
    fake = SimpleNamespace(perf_counter=lambda: next(ticks) * 0.1)
    monkeypatch.setattr("app.gateway.pipeline.time", fake)
    alpha.queue(FakeAdapter.ok(REFUSAL), FakeAdapter.ok("full answer"))
    r = await client.post("/v1/chat/completions", json=BODY)
    assert r.headers["x-prism-escalated"] == "true"
    (event,) = _events(client)
    assert event.upstream_ms == 200  # 100 ms + 100 ms


async def test_budget_counter_matches_both_attempts(
    client: httpx.AsyncClient,
    alpha: FakeAdapter,
    redis: Any,
    engine: AsyncEngine,
) -> None:
    from datetime import UTC, datetime

    from sqlalchemy import select

    from app.gateway.auth import hash_key
    from app.gateway.budget import BudgetTracker
    from app.money import to_nano

    alpha.queue(
        FakeAdapter.ok(REFUSAL, prompt=1234, completion=21),
        FakeAdapter.ok("a full answer", prompt=1234, completion=377),
    )
    r = await client.post("/v1/chat/completions", json=BODY)
    assert r.headers["x-prism-escalated"] == "true"
    expected = _billed("alpha-small", 1234, 21) + _billed("alpha-large", 1234, 377)  # per attempt
    async with engine.connect() as conn:
        key_id = (
            await conn.execute(
                select(virtual_keys.c.id).where(virtual_keys.c.key_hash == hash_key(GOOD))
            )
        ).scalar_one()
    raw = await redis.get(BudgetTracker.counter_key(key_id, datetime.now(UTC)))
    (event,) = _events(client)
    assert int(raw) == to_nano(expected) == to_nano(event.cost_usd)
    assert r.headers["x-prism-cost-usd"] == format_usd(expected)


async def test_model_and_id_after_escalation_and_failed_escalation(
    client: httpx.AsyncClient, alpha: FakeAdapter
) -> None:
    alpha.queue(FakeAdapter.ok(REFUSAL), FakeAdapter.ok("a full answer"))
    r = await client.post("/v1/chat/completions", json=BODY)
    assert r.headers["x-prism-escalated"] == "true"
    assert r.json()["model"] == "smart"  # the alias that really answered
    assert r.json()["id"] == f"chatcmpl-{r.headers['x-prism-request-id']}"
    alpha.queue(FakeAdapter.ok(REFUSAL))
    narrow = await client.post(
        "/v1/chat/completions", json=BODY, headers={"Authorization": f"Bearer {NARROW}"}
    )  # smart not allowed: the refusal comes back unchanged, from fast
    assert "x-prism-escalated" not in narrow.headers and narrow.json()["model"] == "fast"
