from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.config import GatewayConfig
from app.errors import InvalidRequestError, NotFoundError, UpstreamError
from app.ids import new_id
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
    ) -> None:
        self.cfg = cfg
        self.prices = prices
        self.providers = providers

    async def complete(self, alias: str, req: ChatRequest) -> PipelineResult:
        entry = self.cfg.model_aliases.get(alias)
        if entry is None or entry.primary is None:
            raise NotFoundError(f"The model '{alias}' does not exist")
        provider_name, _, model = entry.primary.partition("/")
        adapter = self.providers.get(provider_name)
        if adapter is None:
            raise UpstreamError("Upstream provider unavailable")
        try:
            resp = await adapter.complete(ChatRequest(model, req.messages, req.extra))
        except ProviderError as exc:
            if exc.kind is ErrorKind.CLIENT:
                raise InvalidRequestError("The upstream provider rejected the request") from None
            raise UpstreamError("Upstream provider unavailable") from None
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
        return PipelineResult(resp.body, provider_name, cost, False, str(new_id()))
