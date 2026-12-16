import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.errors import (
    AuthenticationError,
    BudgetExceededError,
    InvalidRequestError,
    ModelNotAllowedError,
    NotFoundError,
    PrismError,
    RateLimitError,
)
from app.gateway.auth import VirtualKey
from app.ids import new_id

# Statuses that are rejections: counted in usage_daily.rejections, not .requests (DESIGN §6).
REJECTIONS = frozenset(
    {
        "rejected_auth",
        "rejected_allowlist",
        "rejected_rate_limit",
        "rejected_budget",
        "rejected_invalid",
        "not_found",
    }
)

_STATUS_BY_ERROR: tuple[tuple[type[PrismError], str], ...] = (
    (AuthenticationError, "rejected_auth"),
    (ModelNotAllowedError, "rejected_allowlist"),
    (RateLimitError, "rejected_rate_limit"),
    (BudgetExceededError, "rejected_budget"),
    (InvalidRequestError, "rejected_invalid"),
    (NotFoundError, "not_found"),
)


def status_for_error(exc: BaseException) -> str:
    for cls, status in _STATUS_BY_ERROR:
        if isinstance(exc, cls):
            return status
    return "upstream_error"


@dataclass
class RequestTrace:
    """Mutable per-request facts, filled as the request moves down the pipeline."""

    requested_model: str
    stream: bool = False
    request_id: str = field(default_factory=lambda: str(new_id()))
    started: float = field(default_factory=time.perf_counter)
    key: VirtualKey | None = None
    fingerprint: str | None = None
    provider: str | None = None
    model: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: Decimal = Decimal(0)  # billed to the tenant
    provider_cost: Decimal = Decimal(0)
    cache: str = "bypass"
    fallback: bool = False
    retries: int = 0
    route_reason: str | None = None
    escalated: bool = False
    upstream_ms: int | None = None
    ttft_ms: int | None = None
    max_tokens_adjusted: int | None = None  # set when a reasoning floor raised max_tokens

    def mark_first_content(self) -> None:
        """Streams only: called just before the first content chunk goes to the client."""
        if self.ttft_ms is None:
            self.ttft_ms = int((time.perf_counter() - self.started) * 1000)


@dataclass(frozen=True)
class UsageEvent:
    id: UUID
    key_id: UUID | None
    key_fingerprint: str | None
    requested_model: str
    resolved_provider: str | None
    resolved_model: str | None
    status: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: Decimal
    cache: str
    fallback: bool
    retries: int
    route_reason: str | None
    stream: bool
    latency_ms: int
    upstream_ms: int | None
    ttft_ms: int | None
    error_type: str | None
    created_at: datetime
    provider_cost_usd: Decimal = Decimal(0)
    escalated: bool = False

    def row(self) -> dict[str, Any]:
        return dict(self.__dict__)


def build_event(trace: RequestTrace, status: str, error_type: str | None = None) -> UsageEvent:
    key_id = trace.key.id if trace.key else None
    return UsageEvent(
        id=UUID(trace.request_id),
        key_id=key_id,
        # Only unauthenticated requests carry a fingerprint; never the raw key.
        key_fingerprint=None if key_id else trace.fingerprint,
        requested_model=trace.requested_model,
        resolved_provider=trace.provider,
        resolved_model=trace.model,
        status=status,
        prompt_tokens=trace.prompt_tokens,
        completion_tokens=trace.completion_tokens,
        cost_usd=trace.cost,
        provider_cost_usd=trace.provider_cost,
        cache=trace.cache,
        fallback=trace.fallback,
        retries=trace.retries,
        route_reason=trace.route_reason,
        escalated=trace.escalated,
        stream=trace.stream,
        latency_ms=int((time.perf_counter() - trace.started) * 1000),
        upstream_ms=trace.upstream_ms,
        ttft_ms=trace.ttft_ms,
        error_type=error_type,
        created_at=datetime.now(UTC),
    )
