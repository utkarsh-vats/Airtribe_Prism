import asyncio
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from app.config import GatewayConfig
from app.errors import InvalidRequestError, UpstreamError
from app.metering.events import RequestTrace
from app.providers.base import (
    ChatChunk,
    ChatRequest,
    ChatResponse,
    ErrorKind,
    ProviderAdapter,
    ProviderError,
)

if TYPE_CHECKING:
    from app.gateway.health import ProviderHealth

Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True)
class Target:
    provider: str
    model: str

    @classmethod
    def parse(cls, target: str) -> Target:
        provider, _, model = target.partition("/")
        return cls(provider, model)


@dataclass(frozen=True)
class Served:
    """Outcome of a successful execution. `retries` = attempts - 1 (DESIGN §8)."""

    target: Target
    fallback: bool
    retries: int


@dataclass(frozen=True)
class Completed(Served):
    response: ChatResponse


@dataclass(frozen=True)
class OpenedStream(Served):
    first: ChatChunk
    chunks: AsyncIterator[ChatChunk]  # remaining chunks; caller must aclose() it


class Executor:
    """Walks a target chain applying the §8 policy table within the attempt and time budget."""

    def __init__(
        self,
        cfg: GatewayConfig,
        providers: dict[str, ProviderAdapter],
        sleep: Sleep = asyncio.sleep,
        rng: random.Random | None = None,
        health: ProviderHealth | None = None,
    ) -> None:
        self._health = health
        self._retry = cfg.retry
        self._deadline_s = cfg.failover_deadline_s
        self._providers = providers
        self._sleep = sleep
        self._rng = rng or random.Random()

    def backoff_s(self, n: int) -> float:
        r = self._retry
        base = r.initial_backoff_ms * r.backoff_multiplier**n / 1000
        return base * (1 + self._rng.uniform(-r.jitter, r.jitter))

    async def complete(
        self, chain: list[Target], req: ChatRequest, trace: RequestTrace
    ) -> Completed:
        async def call(adapter: ProviderAdapter, r: ChatRequest) -> ChatResponse:
            return await adapter.complete(r)

        served, response = await self._run(chain, req, trace, call)
        return Completed(served.target, served.fallback, served.retries, response)

    async def open_stream(
        self, chain: list[Target], req: ChatRequest, trace: RequestTrace
    ) -> OpenedStream:
        """Open the stream and wait for its first chunk; failover is possible until then."""

        async def call(
            adapter: ProviderAdapter, r: ChatRequest
        ) -> tuple[ChatChunk, AsyncIterator[ChatChunk]]:
            chunks = adapter.stream(r).__aiter__()
            try:
                return await chunks.__anext__(), chunks
            except StopAsyncIteration:
                raise ProviderError(ErrorKind.TRANSIENT, 200, "empty provider stream") from None
            except BaseException:
                aclose = getattr(chunks, "aclose", None)
                if aclose is not None:
                    await aclose()
                raise

        served, (first, chunks) = await self._run(chain, req, trace, call)
        return OpenedStream(served.target, served.fallback, served.retries, first, chunks)

    async def _record(self, provider: str, ok: bool, started: float) -> None:
        if self._health is not None:
            await self._health.record(provider, ok, int((time.perf_counter() - started) * 1000))

    async def _run(
        self,
        chain: list[Target],
        req: ChatRequest,
        trace: RequestTrace,
        call: Callable[[ProviderAdapter, ChatRequest], Awaitable[Any]],
    ) -> tuple[Served, Any]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._deadline_s
        attempts = backoffs = 0
        for target in chain:
            adapter = self._providers.get(target.provider)
            if adapter is None:  # optional provider without a key: skipped, not an attempt
                continue
            retried_transient = False
            while attempts < self._retry.max_attempts:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                attempts += 1
                trace.provider, trace.model = target.provider, target.model
                trace.retries, trace.fallback = attempts - 1, target != chain[0]
                started = time.perf_counter()
                try:
                    async with asyncio.timeout(remaining):
                        result = await call(
                            adapter, replace(req, model=target.model, request_id=trace.request_id)
                        )
                except TimeoutError:
                    await self._record(target.provider, False, started)
                    raise UpstreamError("Upstream provider unavailable") from None
                except ProviderError as exc:
                    # a 4xx means the provider answered: not a health failure
                    await self._record(target.provider, exc.kind is ErrorKind.CLIENT, started)
                    if exc.kind is ErrorKind.CLIENT:
                        raise InvalidRequestError(
                            "The upstream provider rejected the request"
                        ) from None
                    if (
                        exc.kind is ErrorKind.TRANSIENT
                        and not retried_transient
                        and attempts < self._retry.max_attempts
                    ):
                        retried_transient = True
                        pause = min(self.backoff_s(backoffs), max(deadline - loop.time(), 0))
                        backoffs += 1
                        await self._sleep(pause)
                        continue
                    break  # DOWN / RATE_LIMITED / TIMEOUT, or a second TRANSIENT: next target
                await self._record(target.provider, True, started)
                return Served(target, target != chain[0], attempts - 1), result
            if attempts >= self._retry.max_attempts or deadline - loop.time() <= 0:
                break
        raise UpstreamError("Upstream provider unavailable")
