import re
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
from app.cache.storable import store_skip_reason
from app.config import GatewayConfig
from app.errors import InvalidRequestError, NotFoundError, PrismError
from app.gateway.auth import VirtualKey
from app.gateway.budget import BudgetTracker
from app.gateway.escalation import ESCALATION_REASON, FAST_ALIAS, SMART_ALIAS, is_refusal
from app.gateway.executor import Executor, Target
from app.gateway.health import ProviderHealth
from app.gateway.sanitize import sanitize
from app.gateway.streaming import CachedStream, Relay, StreamTally
from app.metering.events import RequestTrace
from app.metering.pricing import Price, price_for
from app.money import billed_usd
from app.providers.base import ChatRequest, ProviderAdapter, Usage
from app.router.classify import Classifier

log = structlog.get_logger()
DEFAULT_THRESHOLD = 0.92
_REASONING_KEYS = frozenset({"effort", "max_tokens", "exclude", "enabled"})
EFFORTS = frozenset({"low", "medium", "high"})


def _valid_effort(value: object) -> bool:
    return isinstance(value, str) and value in EFFORTS


REPLAY_WORDS = 4  # words per replayed chunk on a streamed cache hit
_WORD = re.compile(r"\s*\S+\s*|\s+")  # splits on whitespace only, so chunks join back exactly


@dataclass(frozen=True)
class PipelineResult:
    body: dict[str, Any]
    provider: str
    cost: Decimal
    fallback: bool
    request_id: str
    cache: str = "miss"
    route: str | None = None
    escalated: bool = False
    cache_store: str | None = None  # misses only: stored | skipped:<reason>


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
        health: ProviderHealth | None = None,
    ) -> None:
        self.cfg = cfg
        self.prices = prices
        self.providers = providers
        self.budget = budget
        self.executor = executor or Executor(cfg, providers, health=health)
        self.health = health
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

    def _cap(self, alias: str, req: ChatRequest, trace: RequestTrace | None = None) -> ChatRequest:
        """Enforce the alias's max_tokens ceiling: reject above it, default to it when absent.

        Aliases with reasoning settings also get the effort default and the output-token floor.
        """
        req = self._reasoning(alias, req)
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
        floor = self._floor(alias, ceiling)
        if asked and floor and min(asked) < floor:
            extra = dict(req.extra)
            for k in ("max_tokens", "max_completion_tokens"):
                if extra.get(k) is not None:
                    extra[k] = max(extra[k], floor)
            if trace is not None:
                trace.max_tokens_adjusted = floor
            return replace(req, extra=extra)
        if asked:
            return req
        return replace(req, extra={**req.extra, "max_tokens": ceiling})  # null counts as absent

    def _floor(self, alias: str, ceiling: int) -> int | None:
        entry = self.cfg.model_aliases.get(alias)
        settings = entry.reasoning if entry else None
        if settings is None:
            return None
        base = settings.min_output_tokens or 0
        floor = max(base, (settings.budget_tokens or 0) + base)  # budget plus visible output
        return min(floor, ceiling) if floor else None

    def _reasoning(self, alias: str, req: ChatRequest) -> ChatRequest:
        """Validate client reasoning params into `req.reasoning`; else use the alias default.

        The client's `reasoning` / `reasoning_effort` move out of `extra` so the adapter can put
        them in each provider's own format (also on failover); a null counts as absent.
        """
        entry = self.cfg.model_aliases.get(alias)
        settings = entry.reasoning if entry else None
        if settings is None:
            return req
        extra = dict(req.extra)
        effort, nested = extra.pop("reasoning_effort", None), extra.pop("reasoning", None)
        if effort is not None and not _valid_effort(effort):
            raise InvalidRequestError("reasoning_effort must be one of low, medium, high")
        if nested is not None:
            if not isinstance(nested, dict):
                raise InvalidRequestError("reasoning must be an object")
            if nested.get("effort") is not None and not _valid_effort(nested["effort"]):
                raise InvalidRequestError("reasoning.effort must be one of low, medium, high")
            budget = nested.get("max_tokens")
            if budget is not None and (
                not isinstance(budget, int) or isinstance(budget, bool) or budget < 1
            ):
                raise InvalidRequestError("reasoning.max_tokens must be a positive integer")
            ceiling = self.cfg.limits.max_tokens_ceiling.get(alias)
            if budget is not None and ceiling is not None and budget >= ceiling:
                raise InvalidRequestError(
                    f"reasoning.max_tokens must be below the limit of {ceiling} for '{alias}'"
                )
            if nested.get("effort") is not None and budget is not None:
                raise InvalidRequestError("reasoning.effort and reasoning.max_tokens are exclusive")
        spec: dict[str, Any] | None
        known = {k: v for k, v in (nested or {}).items() if k in _REASONING_KEYS and v is not None}
        if known:
            spec = known
        elif effort is not None:
            spec = {"effort": effort}
        elif settings.effort is not None:
            spec = {"effort": settings.effort}
        elif settings.budget_tokens is not None:
            spec = {"max_tokens": settings.budget_tokens}
        else:
            spec = None
        return replace(req, extra=extra, reasoning=spec)

    @staticmethod
    def _wants_usage(req: ChatRequest) -> bool:
        """stream_options.include_usage; anything but a real boolean is a 400, like max_tokens."""
        options = req.extra.get("stream_options")
        if options is None:
            return False
        if not isinstance(options, dict):
            raise InvalidRequestError("stream_options must be an object")
        value = options.get("include_usage")
        if value is not None and not isinstance(value, bool):
            raise InvalidRequestError("stream_options.include_usage must be a boolean")
        return value is True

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
        self,
        alias: str,
        key: VirtualKey,
        slot: _Slot | None,
        body: dict[str, Any],
        served_by: str,
        incomplete: bool = False,
        answered_by: str | None = None,
    ) -> str:
        """Store a finished miss if cacheable; returns the `x-prism-cache-store` value."""
        if slot is None or self.cache is None:
            return "skipped:uncacheable"
        reason = "stream_incomplete" if incomplete else store_skip_reason(body)
        message = body["choices"][0].get("message") if reason is None else None
        if reason is None and not (isinstance(message, dict) and message.get("content")):
            reason = "empty"
        if reason is not None:
            log.info("cache_store_skipped", reason=reason, alias=alias, key_id=str(key.id))
            return f"skipped:{reason}"
        try:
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
                finish_reason=body["choices"][0]["finish_reason"],
                answered_alias=answered_by,
            )
        except Exception:
            log.exception("cache_store_failed")
            return "skipped:store_failed"
        return "stored"

    @staticmethod
    def _hit_body(hit: CacheHit, trace: RequestTrace, model: str) -> dict[str, Any]:
        return sanitize(
            {
                "object": "chat.completion",
                "created": int(time.time()),
                "choices": [
                    {"index": 0, "message": hit.message, "finish_reason": hit.finish_reason}
                ],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            },
            model,
            f"chatcmpl-{trace.request_id}",
        )

    @staticmethod
    def _hit_chunks(
        hit: CacheHit, trace: RequestTrace, model: str, include_usage: bool = False
    ) -> list[dict[str, Any]]:
        """Replay cached text as SSE chunks: role, word groups, finish, optional zero usage."""
        base = {
            "id": f"chatcmpl-{trace.request_id}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
        }

        def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
            return {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}

        words = _WORD.findall(hit.message.get("content") or "")  # whitespace stays attached
        groups = ["".join(words[i : i + REPLAY_WORDS]) for i in range(0, len(words), REPLAY_WORDS)]
        chunks = [chunk({"role": "assistant", "content": ""})]
        chunks += [chunk({"content": g}) for g in groups]
        chunks.append(chunk({}, hit.finish_reason))
        if include_usage:
            zeros = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            chunks.append({**base, "choices": [], "usage": zeros})
        return chunks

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
        original = req
        req = self._cap(alias, req, trace)
        chain = self._chain(alias)
        slot = await self._slot(req, key)
        hit = await self._lookup(alias, key, slot)
        if hit is not None:  # a hit costs $0 and skips the budget check
            self._mark_hit(hit, trace)
            return PipelineResult(
                self._hit_body(hit, trace, hit.answered_alias or alias),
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
        body, provider, fallback = done.response.body, done.target.provider, done.fallback
        escalated = False
        answered_by: str | None = None  # the alias that really answered, if not `alias`
        refused = is_refusal(body)
        if refused and alias == FAST_ALIAS:
            second = await self._escalate(original, key, trace)
            if second is not None:
                body, provider, fallback = (
                    second.response.body,
                    second.target.provider,
                    second.fallback,
                )
                escalated, answered_by = True, SMART_ALIAS
                route = SMART_ALIAS if route is not None else None
        stored = await self._store(
            alias, key, slot, body, provider, answered_by=answered_by
        )  # a refusal is never stored
        return PipelineResult(
            sanitize(body, answered_by or alias, f"chatcmpl-{trace.request_id}"),
            provider,
            trace.cost,
            fallback,
            trace.request_id,
            "miss",
            route,
            escalated,
            stored,
        )

    async def _escalate(self, req: ChatRequest, key: VirtualKey, trace: RequestTrace) -> Any:
        """Retry a refused fast-chain request once on the smart chain (non-stream only).

        Returns the second Completed, or None when escalation is not allowed (smart not in the
        allowlist or not configured, budget exhausted, ceiling exceeded, or smart failed): the
        caller then returns the original refusal unchanged. Both attempts are billed.
        """
        if SMART_ALIAS not in key.allowlist or SMART_ALIAS not in self.cfg.model_aliases:
            return None
        try:
            capped = self._cap(SMART_ALIAS, req)
            await self.budget.check(key.id, key.monthly_budget_usd)
            first = (trace.cost, trace.provider_cost, trace.prompt_tokens, trace.completion_tokens)
            first_target = (trace.provider, trace.model, trace.fallback, trace.retries)
            first_ms = trace.upstream_ms or 0
            t0 = time.perf_counter()
            try:
                done = await self.executor.complete(self._chain(SMART_ALIAS), capped, trace)
            except PrismError:
                trace.provider, trace.model, trace.fallback, trace.retries = first_target
                raise
            finally:
                trace.upstream_ms = first_ms + int((time.perf_counter() - t0) * 1000)
        except PrismError:
            return None
        trace.provider, trace.model = done.target.provider, done.target.model
        trace.fallback, trace.retries = done.fallback, done.retries
        trace.provider_cost, trace.prompt_tokens, trace.completion_tokens = Decimal(0), 0, 0
        billed = self._cost(done.target.model, done.response.usage, trace)  # attempt 2 only
        trace.cost = first[0] + billed
        trace.provider_cost = first[1] + trace.provider_cost
        trace.prompt_tokens += first[2]
        trace.completion_tokens += first[3]
        trace.escalated = True
        trace.route_reason = (
            f"{trace.route_reason} → {ESCALATION_REASON}"
            if trace.route_reason
            else ESCALATION_REASON
        )
        await self.budget.settle(key.id, billed)
        return done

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
        req = self._cap(alias, req, trace)
        wants_usage = self._wants_usage(req)  # validate before any lookup or upstream call
        chain = self._chain(alias)
        slot = await self._slot(req, key)
        hit = await self._lookup(alias, key, slot)
        if hit is not None:
            self._mark_hit(hit, trace)
            chunks = self._hit_chunks(hit, trace, hit.answered_alias or alias, wants_usage)
            body = CachedStream(chunks, lambda: finish("cache_hit", None), trace)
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

        tally = StreamTally()

        async def finalize(status: str, error_type: str | None, usage: Usage | None) -> None:
            try:
                trace.cost = self._cost(opened.target.model, usage, trace)
                await self.budget.settle(key.id, trace.cost)
            finally:
                finish(status, error_type)  # the usage event is never lost
            incomplete = status != "ok" or not tally.delivered
            await self._store(
                alias, key, slot, tally.body(alias), opened.target.provider, incomplete
            )

        return StreamPlan(
            opened.target.provider,
            opened.fallback,
            trace.request_id,
            Relay(
                opened,
                finalize,
                tally,
                wants_usage,
                trace,
                model=alias,
                response_id=f"chatcmpl-{trace.request_id}",
            ),
            "miss",
            route,
        )
