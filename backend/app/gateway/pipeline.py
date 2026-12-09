import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.config import GatewayConfig
from app.errors import NotFoundError
from app.gateway.auth import VirtualKey
from app.gateway.budget import BudgetTracker
from app.gateway.executor import Executor, Target
from app.gateway.streaming import Relay
from app.metering.events import RequestTrace
from app.metering.pricing import Price, price_for
from app.money import cost_usd
from app.providers.base import ChatRequest, ProviderAdapter, Usage


@dataclass(frozen=True)
class PipelineResult:
    body: dict[str, Any]
    provider: str
    cost: Decimal
    fallback: bool
    request_id: str


@dataclass(frozen=True)
class StreamPlan:
    """Headers are final (first chunk received); `body` relays the stream and finalises it."""

    provider: str
    fallback: bool
    request_id: str
    body: Relay


class Pipeline:
    """Request path after rate limiting: resolve alias, budget check, execute, settle."""

    def __init__(
        self,
        cfg: GatewayConfig,
        prices: dict[str, Price],
        providers: dict[str, ProviderAdapter],
        budget: BudgetTracker,
        executor: Executor | None = None,
    ) -> None:
        self.cfg = cfg
        self.prices = prices
        self.providers = providers
        self.budget = budget
        self.executor = executor or Executor(cfg, providers)

    def _chain(self, alias: str) -> list[Target]:
        entry = self.cfg.model_aliases.get(alias)
        if entry is None or entry.primary is None:
            raise NotFoundError(f"The model '{alias}' does not exist")
        return [Target.parse(t) for t in [entry.primary, *entry.fallbacks]]

    def _cost(self, model: str, usage: Usage | None, trace: RequestTrace) -> Decimal:
        if usage is None:
            return Decimal(0)
        price = price_for(self.prices, model)
        trace.prompt_tokens, trace.completion_tokens = usage.prompt_tokens, usage.completion_tokens
        return cost_usd(
            usage.prompt_tokens, usage.completion_tokens, price.input_per_1m, price.output_per_1m
        )

    async def complete(
        self, alias: str, req: ChatRequest, key: VirtualKey, trace: RequestTrace
    ) -> PipelineResult:
        chain = self._chain(alias)
        # Cache slot (S15) goes here: a hit costs $0 and skips the budget check.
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
        return PipelineResult(
            done.response.body, done.target.provider, trace.cost, done.fallback, trace.request_id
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
        chain = self._chain(alias)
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
        )
