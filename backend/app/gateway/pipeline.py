import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.config import GatewayConfig
from app.errors import InvalidRequestError, NotFoundError, UpstreamError
from app.gateway.auth import VirtualKey
from app.gateway.budget import BudgetTracker
from app.metering.events import RequestTrace
from app.metering.pricing import Price, price_for
from app.money import cost_usd
from app.providers.base import ChatRequest, ErrorKind, ProviderAdapter, ProviderError


@dataclass(frozen=True)
class PipelineResult:
    body: dict[str, Any]
    provider: str
    cost: Decimal
    fallback: bool
    request_id: str


class Pipeline:
    """Request path skeleton: resolve alias, call the primary target, price the usage."""

    def __init__(
        self,
        cfg: GatewayConfig,
        prices: dict[str, Price],
        providers: dict[str, ProviderAdapter],
        budget: BudgetTracker,
    ) -> None:
        self.cfg = cfg
        self.prices = prices
        self.providers = providers
        self.budget = budget

    async def complete(
        self, alias: str, req: ChatRequest, key: VirtualKey, trace: RequestTrace
    ) -> PipelineResult:
        entry = self.cfg.model_aliases.get(alias)
        if entry is None or entry.primary is None:
            raise NotFoundError(f"The model '{alias}' does not exist")
        # Cache slot (S15) goes here: a hit costs $0 and skips the budget check.
        await self.budget.check(key.id, key.monthly_budget_usd)
        provider_name, _, model = entry.primary.partition("/")
        trace.provider, trace.model, trace.cache = provider_name, model, "miss"
        adapter = self.providers.get(provider_name)
        if adapter is None:
            raise UpstreamError("Upstream provider unavailable")
        t0 = time.perf_counter()
        try:
            resp = await adapter.complete(ChatRequest(model, req.messages, req.extra))
        except ProviderError as exc:
            trace.upstream_ms = int((time.perf_counter() - t0) * 1000)
            if exc.kind is ErrorKind.CLIENT:
                raise InvalidRequestError("The upstream provider rejected the request") from None
            raise UpstreamError("Upstream provider unavailable") from None
        trace.upstream_ms = int((time.perf_counter() - t0) * 1000)
        usage = resp.usage
        cost = Decimal(0)
        if usage is not None:
            price = price_for(self.prices, model)
            cost = cost_usd(
                usage.prompt_tokens,
                usage.completion_tokens,
                price.input_per_1m,
                price.output_per_1m,
            )
            trace.prompt_tokens, trace.completion_tokens = (
                usage.prompt_tokens,
                usage.completion_tokens,
            )
        trace.cost = cost
        await self.budget.settle(key.id, cost)
        return PipelineResult(resp.body, provider_name, cost, False, trace.request_id)
