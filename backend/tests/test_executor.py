import random

import pytest

from app.config import load_config
from app.errors import InvalidRequestError, UpstreamError
from app.gateway.executor import Executor, Target
from app.metering.events import RequestTrace
from app.metering.pricing import load_prices
from app.providers.base import ChatChunk, ChatRequest, ErrorKind, ProviderError, Usage
from app.providers.fake import FakeAdapter
from tests.test_config import DATA, PRICES

REQ = ChatRequest("x", [{"role": "user", "content": "hi"}])
CHAIN = [Target("alpha", "alpha-small"), Target("beta", "beta-small")]


def _err(kind: ErrorKind) -> ProviderError:
    return ProviderError(kind, None, "boom")


class Env:
    def __init__(self, deadline: float | None = None) -> None:
        cfg = load_config(DATA / "gateway.json", load_prices(PRICES))
        if deadline is not None:
            cfg = cfg.model_copy(update={"failover_deadline_s": deadline})
        self.alpha, self.beta = FakeAdapter("alpha"), FakeAdapter("beta")
        self.sleeps: list[float] = []

        async def sleep(s: float) -> None:
            self.sleeps.append(s)

        self.ex = Executor(
            cfg, {"alpha": self.alpha, "beta": self.beta}, sleep=sleep, rng=random.Random(1)
        )
        self.trace = RequestTrace("fast")


@pytest.mark.parametrize("kind", [ErrorKind.DOWN, ErrorKind.RATE_LIMITED, ErrorKind.TIMEOUT])
async def test_next_target_immediately(kind: ErrorKind) -> None:
    e = Env()
    e.alpha.queue(_err(kind))
    done = await e.ex.complete(CHAIN, REQ, e.trace)
    assert (done.target.provider, done.fallback, done.retries) == ("beta", True, 1)
    assert e.sleeps == [] and len(e.alpha.calls) == 1
    assert (e.trace.provider, e.trace.fallback, e.trace.retries) == ("beta", True, 1)


async def test_transient_retries_same_target_once_after_backoff() -> None:
    e = Env()
    e.alpha.queue(_err(ErrorKind.TRANSIENT), FakeAdapter.ok())
    done = await e.ex.complete(CHAIN, REQ, e.trace)
    assert (done.target.provider, done.fallback, done.retries) == ("alpha", False, 1)
    assert len(e.alpha.calls) == 2 and len(e.sleeps) == 1 and 0.16 <= e.sleeps[0] <= 0.24


async def test_transient_twice_moves_on_within_attempt_budget() -> None:
    e = Env()
    e.alpha.queue(_err(ErrorKind.TRANSIENT), _err(ErrorKind.TRANSIENT))
    done = await e.ex.complete(CHAIN, REQ, e.trace)
    assert (done.target.provider, done.fallback, done.retries) == ("beta", True, 2)
    assert len(e.alpha.calls) == 2 and len(e.beta.calls) == 1


async def test_client_error_stops_without_failover() -> None:
    e = Env()
    e.alpha.queue(_err(ErrorKind.CLIENT))
    with pytest.raises(InvalidRequestError):
        await e.ex.complete(CHAIN, REQ, e.trace)
    assert e.beta.calls == []


async def test_max_three_attempts_then_502() -> None:
    e = Env()
    e.alpha.queue(_err(ErrorKind.DOWN))
    e.beta.queue(_err(ErrorKind.DOWN))
    chain = [*CHAIN, Target("alpha", "alpha-large"), Target("beta", "beta-large")]
    e.alpha.queue(_err(ErrorKind.DOWN))
    with pytest.raises(UpstreamError):
        await e.ex.complete(chain, REQ, e.trace)
    assert len(e.alpha.calls) + len(e.beta.calls) == 3  # the 4th target is never tried


async def test_all_targets_down_is_502() -> None:
    e = Env()
    e.alpha.queue(_err(ErrorKind.DOWN))
    e.beta.queue(_err(ErrorKind.DOWN))
    with pytest.raises(UpstreamError):
        await e.ex.complete(CHAIN, REQ, e.trace)


async def test_deadline_bounds_the_whole_loop() -> None:
    e = Env(deadline=0.05)
    e.alpha.delay = 5  # would hang far past the deadline
    with pytest.raises(UpstreamError):
        await e.ex.complete(CHAIN, REQ, e.trace)
    assert e.beta.calls == []


async def test_missing_optional_provider_is_skipped_without_an_attempt() -> None:
    e = Env()
    done = await e.ex.complete([Target("gemini", "g"), *CHAIN], REQ, e.trace)
    assert done.target.provider == "alpha" and done.fallback is True and done.retries == 0


def test_backoff_is_exponential_with_jitter() -> None:
    e = Env()
    for n, base in [(0, 0.2), (1, 0.4), (2, 0.8)]:
        assert base * 0.8 <= e.ex.backoff_s(n) <= base * 1.2


async def test_open_stream_fails_over_before_first_chunk() -> None:
    e = Env()
    e.alpha.queue(_err(ErrorKind.DOWN))
    e.beta.set_stream([ChatChunk({"n": 1}), ChatChunk({"n": 2}, Usage(3, 4))])
    opened = await e.ex.open_stream(CHAIN, REQ, e.trace)
    assert opened.target.provider == "beta" and opened.fallback and opened.first.data == {"n": 1}
    assert [c.data async for c in opened.chunks] == [{"n": 2}]


async def test_empty_stream_counts_as_transient() -> None:
    e = Env()
    e.alpha.set_stream([])
    e.beta.set_stream([ChatChunk({"n": 1})])
    opened = await e.ex.open_stream(CHAIN, REQ, e.trace)
    assert (opened.target.provider, opened.retries) == ("beta", 2)  # alpha twice, then beta
