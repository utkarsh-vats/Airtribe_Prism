import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import structlog
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.gateway.executor import OpenedStream
from app.providers.base import ProviderError, Usage

log = structlog.get_logger()

DONE = b"data: [DONE]\n\n"
HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
_ERROR = {
    "error": {
        "message": "Upstream provider error",
        "type": "upstream_error",
        "code": "upstream_error",
    }
}

Finalize = Callable[[str, str | None, Usage | None], Any]

# Finalisers run as their own tasks so a client disconnect (which cancels the response task,
# and keeps cancelling any await inside it) cannot stop settlement or the usage event.
_background: set[asyncio.Task[None]] = set()


def encode(data: dict[str, Any]) -> bytes:
    return b"data: " + json.dumps(data, separators=(",", ":")).encode() + b"\n\n"


class Relay:
    """Relays upstream chunks; `close()` is idempotent and runs `finalize` exactly once.

    The status defaults to client_disconnected: it is only upgraded when the stream really
    finished (ok) or failed (stream_aborted). close() also covers a stream that never started
    iterating, e.g. a client that leaves while headers are being sent.
    """

    def __init__(self, opened: OpenedStream, finalize: Finalize) -> None:
        self._opened = opened
        self._finalize = finalize
        self._usage = opened.first.usage
        self._status = "client_disconnected"
        self._error_type: str | None = None
        self._closed = False

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self._run()

    async def _run(self) -> AsyncIterator[bytes]:
        try:
            yield encode(self._opened.first.data)
            async for chunk in self._opened.chunks:
                self._usage = chunk.usage or self._usage
                yield encode(chunk.data)
            self._status = "ok"
            yield DONE
        except ProviderError:
            self._abort()
            yield encode(_ERROR)
            yield DONE
        except Exception:
            log.exception("stream_relay_failed")
            self._abort()
            yield encode(_ERROR)
            yield DONE
        finally:
            self.close()

    def _abort(self) -> None:
        self._status, self._error_type = "stream_aborted", "upstream_error"

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        task = asyncio.create_task(self._finish())
        _background.add(task)
        task.add_done_callback(_background.discard)

    async def _finish(self) -> None:
        try:
            aclose = getattr(self._opened.chunks, "aclose", None)
            if aclose is not None:
                await aclose()  # cancels the upstream request
        except Exception:
            log.exception("stream_upstream_close_failed")
        try:
            await self._finalize(self._status, self._error_type, self._usage)
        except Exception:
            log.exception("stream_finalize_failed")


class CachedStream:
    """A cache hit as a stream: one content chunk, a final chunk, [DONE]. Costs nothing."""

    def __init__(self, chunks: list[dict[str, Any]], finish: Callable[[], None]) -> None:
        self._chunks = chunks
        self._finish = finish
        self._closed = False

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self._run()

    async def _run(self) -> AsyncIterator[bytes]:
        try:
            for chunk in self._chunks:
                yield encode(chunk)
            yield DONE
        finally:
            self.close()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._finish()


class RelayResponse(StreamingResponse):
    """StreamingResponse that always closes its relay, even if iteration never began."""

    def __init__(self, relay: Relay | CachedStream, **kwargs: Any) -> None:
        super().__init__(relay, **kwargs)
        self._relay = relay

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._relay.close()
