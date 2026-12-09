import asyncio
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date
from decimal import Decimal
from uuid import UUID

import structlog
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db import request_logs, usage_daily
from app.metering.events import REJECTIONS, UsageEvent

log = structlog.get_logger()

FLUSH_INTERVAL_S = 0.25
MAX_BATCH = 200
_STOP = object()


@dataclass
class _Daily:
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: Decimal = Decimal(0)
    provider_cost: Decimal = Decimal(0)
    cache_hits: int = 0
    rejections: int = 0


def aggregate(events: list[UsageEvent]) -> dict[tuple[UUID, date, str], _Daily]:
    """Fold events into usage_daily deltas. Rejections and cache hits land on model '-'.

    A rejection counts in `rejections` only; every other exit counts in `requests`.
    Events without a key (bad credentials) have no usage_daily row, only a log row.
    """
    out: dict[tuple[UUID, date, str], _Daily] = defaultdict(_Daily)
    for e in events:
        if e.key_id is None:
            continue
        model = "-" if e.status in REJECTIONS or e.status == "cache_hit" else e.resolved_model
        d = out[(e.key_id, e.created_at.astimezone(UTC).date(), model or "-")]
        if e.status in REJECTIONS:
            d.rejections += 1
            continue
        d.requests += 1
        d.prompt_tokens += e.prompt_tokens
        d.completion_tokens += e.completion_tokens
        d.cost += e.cost_usd
        d.provider_cost += e.provider_cost_usd
        d.cache_hits += e.status == "cache_hit"
    return out


class UsageWriter:
    """In-process queue; one background task flushes every 250 ms or 200 events (DESIGN §14)."""

    def __init__(
        self,
        engine: AsyncEngine,
        interval_s: float = FLUSH_INTERVAL_S,
        max_batch: int = MAX_BATCH,
    ) -> None:
        self._engine = engine
        self._interval = interval_s
        self._max_batch = max_batch
        self._queue: asyncio.Queue[UsageEvent | object] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="usage-writer")

    def enqueue(self, event: UsageEvent) -> None:
        if self._closed:
            log.error("usage_event_dropped_after_close", request_id=str(event.id))
            return
        self._queue.put_nowait(event)

    async def stop(self) -> None:
        """Flush everything queued so far, then end the task."""
        self._closed = True
        self._queue.put_nowait(_STOP)
        if self._task is not None:
            await self._task

    async def _run(self) -> None:
        stopping = False
        while not stopping:
            batch, stopping = await self._collect()
            if batch:
                await self._flush(batch)

    async def _collect(self) -> tuple[list[UsageEvent], bool]:
        batch: list[UsageEvent] = []
        loop = asyncio.get_running_loop()
        first = await self._queue.get()
        if first is _STOP:
            return batch, True
        assert isinstance(first, UsageEvent)
        batch.append(first)
        deadline = loop.time() + self._interval
        while len(batch) < self._max_batch:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                item = await asyncio.wait_for(self._queue.get(), timeout=remaining)
            except TimeoutError:
                break
            if item is _STOP:
                return batch, True
            assert isinstance(item, UsageEvent)
            batch.append(item)
        return batch, False

    async def _flush(self, batch: list[UsageEvent]) -> None:
        for attempt in (1, 2):
            try:
                await self._write(batch)
                return
            except Exception:
                log.exception("usage_flush_failed", attempt=attempt, events=len(batch))
        log.error("usage_events_lost", events=len(batch))

    async def _write(self, batch: list[UsageEvent]) -> None:
        deltas = aggregate(batch)
        async with self._engine.begin() as conn:
            await conn.execute(request_logs.insert(), [e.row() for e in batch])
            if deltas:
                stmt = insert(usage_daily).values(
                    [
                        {
                            "key_id": k,
                            "day": day,
                            "model": model,
                            "requests": d.requests,
                            "prompt_tokens": d.prompt_tokens,
                            "completion_tokens": d.completion_tokens,
                            "cost_usd": d.cost,
                            "provider_cost_usd": d.provider_cost,
                            "cache_hits": d.cache_hits,
                            "rejections": d.rejections,
                        }
                        for (k, day, model), d in deltas.items()
                    ]
                )
                ex = stmt.excluded
                await conn.execute(
                    stmt.on_conflict_do_update(
                        index_elements=["key_id", "day", "model"],
                        set_={
                            c: getattr(usage_daily.c, c) + getattr(ex, c)
                            for c in (
                                "requests",
                                "prompt_tokens",
                                "completion_tokens",
                                "cost_usd",
                                "provider_cost_usd",
                                "cache_hits",
                                "rejections",
                            )
                        },
                    )
                )
