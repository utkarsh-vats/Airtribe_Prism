import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

import structlog

from app.cache.embedder import Embedder
from app.cache.guard import (
    effective_threshold,
    guard_hash,
    is_cacheable,
    last_user_text,
    sys_hash,
)
from app.cache.service import CacheHit, CacheService
from app.config import GatewayConfig
from app.errors import InvalidRequestError, NotFoundError
from app.gateway.auth import VirtualKey
from app.gateway.budget import BudgetTracker
from app.gateway.executor import Executor, Target
from app.gateway.streaming import CachedStream, Relay
from app.metering.events import RequestTrace
from app.metering.pricing import Price, price_for
from app.money import billed_usd
from app.providers.base import ChatRequest, ProviderAdapter, Usage
from app.router.classify import Classifier

log = structlog.get_logger()
DEFAULT_THRESHOLD = 0.92


@dataclass(frozen=True)
class PipelineResult:
    body: dict[str, Any]
    provider: str
    cost: Decimal
    fallback: bool
    request_id: str
    cache: str = "miss"
    route: str | None = None


@dataclass
class _Slot:
    """What a cacheable request needs for lookup and, on a miss, for the store."""

    embedding: list[float]
    sys_hash: str
    guard: str
    prompt: str


@dataclass(frozen=True)
class StreamPlan:
    """Headers are final (first chunk received); `body` relays the stream and finalises it."""

    provider: str
    fallback: bool
    request_id: str
    body: Relay | CachedStream
    cache: str = "miss"
    route: str | None = None


class Pipeline:
    """Request path after rate limiting: resolve alias, budget check, execute, settle."""

    def __init__(
        self,
        cfg: GatewayConfig,
        prices: dict[str, Price],
        providers: dict[str, ProviderAdapter],
        budget: BudgetTracker,
        executor: Executor | None = None,
        cache: CacheService | None = None,
        embedder: Embedder | None = None,
        classifier: Classifier | None = None,
    ) -> None:
        self.cfg = cfg
        self.prices = prices
        self.providers = providers
        self.budget = budget
        self.executor = executor or Executor(cfg, providers)
        self.cache = cache
        self.embedder = embedder
        self.classifier = classifier

    async def _resolve(
        self, alias: str, req: ChatRequest, trace: RequestTrace
    ) -> tuple[str, str | None]:
        """`auto` becomes fast or smart; returns (alias to execute, tier or None)."""
        entry = self.cfg.model_aliases.get(alias)
        if entry is None or entry.route_by_difficulty is None:
            return alias, None
        if self.classifier is None:
            raise NotFoundError(f"The model '{alias}' is not available")
        route = await self.classifier.classify(last_user_text(req.messages))
        trace.route_reason = route.reason
        kind = "complex" if route.tier == "smart" else "simple"
        return entry.route_by_difficulty[kind], route.tier

    def _cap(self, alias: str, req: ChatRequest) -> ChatRequest:
        """Enforce the alias's max_tokens ceiling: reject above it, default to it when absent."""
        ceiling = self.cfg.limits.max_tokens_ceiling.get(alias)
        if ceiling is None:
            return req
        asked = [
            req.extra[k]
            for k in ("max_tokens", "max_completion_tokens")
            if req.extra.get(k) is not None
        ]
        if any(not isinstance(v, int) or isinstance(v, bool) or v < 1 for v in asked):
            raise InvalidRequestError("max_tokens must be a positive integer")
        if any(v > ceiling for v in asked):
            raise InvalidRequestError(f"max_tokens exceeds the limit of {ceiling} for '{alias}'")
        if asked:
            return req
        return replace(req, extra={**req.extra, "max_tokens": ceiling})  # null counts as absent

    async def _slot(self, req: ChatRequest, key: VirtualKey) -> _Slot | None:
        if self.cache is None or self.embedder is None or not is_cacheable(req, key.cache_enabled):
            return None
        text = last_user_text(req.messages)
        embedding = await self.embedder.embed(text)
        if embedding is None:
            return None
        return _Slot(embedding, sys_hash(req.messages), guard_hash(text), text)

    async def _lookup(self, alias: str, key: VirtualKey, slot: _Slot | None) -> CacheHit | None:
        if slot is None or self.cache is None:
            return None
        own = float(key.cache_threshold) if key.cache_threshold is not None else DEFAULT_THRESHOLD
        threshold = effective_threshold(key.team, own, self.cfg.cache_threshold_overrides)
        try:
            return await self.cache.lookup(
                key.id, alias, slot.sys_hash, slot.guard, slot.embedding, threshold or own
            )
        except Exception:
            log.exception("cache_lookup_failed")
            return None

    async def _store(
        self, alias: str, key: VirtualKey, slot: _Slot | None, body: dict[str, Any], served_by: str
    ) -> None:
        if slot is None or self.cache is None:
            return
        try:
            message = body["choices"][0]["message"]
            if not message.get("content"):
                return
            await self.cache.store(
                key.id,
                alias,
                slot.sys_hash,
                slot.guard,
                slot.embedding,
                slot.prompt,
                message,
                str(body.get("model", alias)),
                served_by,
            )
        except Exception:
            log.exception("cache_store_failed")

    @staticmethod
    def _hit_body(hit: CacheHit, trace: RequestTrace) -> dict[str, Any]:
        return {
            "id": f"chatcmpl-{trace.request_id}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": hit.model,
            "choices": [{"index": 0, "message": hit.message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }

    @staticmethod
    def _hit_chunks(hit: CacheHit, trace: RequestTrace) -> list[dict[str, Any]]:
        base = {
            "id": f"chatcmpl-{trace.request_id}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": hit.model,
        }
        delta = {"role": "assistant", "content": hit.message.get("content", "")}
        return [
            {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ]

    @staticmethod
    def _mark_hit(hit: CacheHit, trace: RequestTrace) -> None:
        trace.cache = "hit"
        trace.provider, trace.model = hit.served_by, hit.model

    def _chain(self, alias: str) -> list[Target]:
        entry = self.cfg.model_aliases.get(alias)
        if entry is None or entry.primary is None:
            raise NotFoundError(f"The model '{alias}' does not exist")
        return [Target.parse(t) for t in [entry.primary, *entry.fallbacks]]

    def _cost(self, model: str, usage: Usage | None, trace: RequestTrace) -> Decimal:
        """Returns the BILLED cost (provider cost + markup); the provider cost goes on the trace."""
        if usage is None:
            return Decimal(0)
        price = price_for(self.prices, model)
        trace.prompt_tokens, trace.completion_tokens = usage.prompt_tokens, usage.completion_tokens
        trace.provider_cost, billed = billed_usd(
            usage.prompt_tokens,
            usage.completion_tokens,
            price.input_per_1m,
            price.output_per_1m,
            self.cfg.pricing.markup_for(trace.provider or ""),
        )
        return billed

    async def complete(
        self, alias: str, req: ChatRequest, key: VirtualKey, trace: RequestTrace
    ) -> PipelineResult:
        alias, route = await self._resolve(alias, req, trace)
        req = self._cap(alias, req)
        chain = self._chain(alias)
        slot = await self._slot(req, key)
        hit = await self._lookup(alias, key, slot)
        if hit is not None:  # a hit costs $0 and skips the budget check
            self._mark_hit(hit, trace)
            return PipelineResult(
                self._hit_body(hit, trace),
                hit.served_by,
                Decimal(0),
                False,
                trace.request_id,
                "hit",
                route,
            )
        await self.budget.check(key.id, key.monthly_budget_usd)
        trace.cache = "miss"
        t0 = time.perf_counter()
        try:
            done = await self.executor.complete(chain, req, trace)
        finally:
            trace.upstream_ms = int((time.perf_counter() - t0) * 1000)
        trace.provider, trace.model = done.target.provider, done.target.model
        trace.fallback, trace.retries = done.fallback, done.retries
        trace.cost = self._cost(done.target.model, done.response.usage, trace)
        await self.budget.settle(key.id, trace.cost)
        await self._store(alias, key, slot, done.response.body, done.target.provider)
        return PipelineResult(
            done.response.body,
            done.target.provider,
            trace.cost,
            done.fallback,
            trace.request_id,
            "miss",
            route,
        )

    async def stream(
        self,
        alias: str,
        req: ChatRequest,
        key: VirtualKey,
        trace: RequestTrace,
        finish: Callable[[str, str | None], None],
    ) -> StreamPlan:
        """`finish(status, error_type)` enqueues the usage event once the stream has ended."""
        alias, route = await self._resolve(alias, req, trace)
        req = self._cap(alias, req)
        chain = self._chain(alias)
        hit = await self._lookup(alias, key, await self._slot(req, key))
        if hit is not None:
            self._mark_hit(hit, trace)
            body = CachedStream(self._hit_chunks(hit, trace), lambda: finish("cache_hit", None))
            return StreamPlan(hit.served_by, False, trace.request_id, body, "hit", route)
        await self.budget.check(key.id, key.monthly_budget_usd)
        trace.cache = "miss"
        t0 = time.perf_counter()
        try:
            opened = await self.executor.open_stream(chain, req, trace)
        finally:
            trace.upstream_ms = int((time.perf_counter() - t0) * 1000)  # time to first chunk
        trace.provider, trace.model = opened.target.provider, opened.target.model
        trace.fallback, trace.retries = opened.fallback, opened.retries

        async def finalize(status: str, error_type: str | None, usage: Usage | None) -> None:
            try:
                trace.cost = self._cost(opened.target.model, usage, trace)
                await self.budget.settle(key.id, trace.cost)
            finally:
                finish(status, error_type)  # the usage event is never lost

        return StreamPlan(
            opened.target.provider,
            opened.fallback,
            trace.request_id,
            Relay(opened, finalize),
            "miss",
            route,
        )
