import asyncio
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

import structlog
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.gateway.executor import OpenedStream
from app.gateway.sanitize import sanitize
from app.metering.events import RequestTrace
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


@dataclass
class StreamTally:
    """What a relayed stream said, for rebuilding a cacheable response from choice 0.

    `delivered` is set only once the client has received the final [DONE]; a disconnect or an
    abort leaves it False, so a partial answer is never mistaken for a complete one.
    """

    parts: list[str] = field(default_factory=list)
    model: str | None = None
    finish_reason: str | None = None
    tool_calls: bool = False
    multi_choice: bool = False  # a second choice, or a choice we could not read
    delivered: bool = False

    def add(self, data: dict[str, Any]) -> None:
        self.model = self.model or data.get("model")
        choices = data.get("choices")
        for choice in choices if isinstance(choices, list) else []:
            if not isinstance(choice, dict):
                continue
            if choice.get("index", 0) != 0:
                self.multi_choice = True
                continue
            delta = choice.get("delta")
            if not isinstance(delta, dict):
                self.multi_choice = True
                continue
            if delta.get("tool_calls") or delta.get("function_call"):
                self.tool_calls = True
            if isinstance(delta.get("content"), str):
                self.parts.append(delta["content"])
            self.finish_reason = choice.get("finish_reason") or self.finish_reason

    @property
    def text(self) -> str:
        return "".join(self.parts)

    def body(self, fallback_model: str) -> dict[str, Any]:
        """A non-stream-shaped response, so the stream and non-stream paths share one store."""
        message: dict[str, Any] = {"role": "assistant", "content": self.text}
        if self.tool_calls:
            message["tool_calls"] = [{}]  # marker only; the deltas are not reassembled
        choices: list[dict[str, Any]] = [
            {"index": 0, "message": message, "finish_reason": self.finish_reason}
        ]
        if self.multi_choice:
            choices.append({"index": 1})
        return {
            "object": "chat.completion",
            "model": self.model or fallback_model,
            "choices": choices,
        }


def _has_content(data: dict[str, Any]) -> bool:
    choices = data.get("choices")
    for choice in choices if isinstance(choices, list) else []:
        delta = choice.get("delta") if isinstance(choice, dict) else None
        if isinstance(delta, dict) and delta.get("content"):
            return True
    return False


def _usage_only(data: dict[str, Any]) -> bool:
    return data.get("choices") == [] and data.get("usage") is not None


class Relay:
    """Relays upstream chunks; `close()` is idempotent and runs `finalize` exactly once.

    The status defaults to client_disconnected: it is only upgraded when the stream really
    finished (ok) or failed (stream_aborted). close() also covers a stream that never started
    iterating, e.g. a client that leaves while headers are being sent.
    """

    def __init__(
        self,
        opened: OpenedStream,
        finalize: Finalize,
        tally: StreamTally | None = None,
        forward_usage: bool = True,
        trace: RequestTrace | None = None,
        *,
        model: str,
        response_id: str,
    ) -> None:
        self._trace = trace
        self._response_id = response_id
        self._model = model  # what clients see as `model`, never the upstream id
        self._opened = opened
        self._finalize = finalize
        self._tally = tally or StreamTally()
        self._forward_usage = forward_usage  # False: drop the usage-only chunk we asked for
        self._usage = opened.first.usage
        self._status = "client_disconnected"
        self._error_type: str | None = None
        self._closed = False

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self._run()

    async def _run(self) -> AsyncIterator[bytes]:
        try:
            if self._forward(self._opened.first.data):
                self._mark(self._opened.first.data)
                yield encode(sanitize(self._opened.first.data, self._model, self._response_id))
            async for chunk in self._opened.chunks:
                self._usage = chunk.usage or self._usage
                if self._forward(chunk.data):
                    self._mark(chunk.data)
                    yield encode(sanitize(chunk.data, self._model, self._response_id))
            self._status = "ok"
            yield DONE
            self._tally.delivered = True  # not reached if the client left at the last chunk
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

    def _mark(self, data: dict[str, Any]) -> None:
        if self._trace is not None and _has_content(data):
            self._trace.mark_first_content()

    def _forward(self, data: dict[str, Any]) -> bool:
        self._tally.add(data)
        return self._forward_usage or not _usage_only(data)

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
    """A cache hit as a stream: pre-built replay chunks (role, word groups, stop), [DONE]. Free."""

    def __init__(
        self,
        chunks: list[dict[str, Any]],
        finish: Callable[[], None],
        trace: RequestTrace | None = None,
    ) -> None:
        self._trace = trace
        self._chunks = chunks
        self._finish = finish
        self._closed = False

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self._run()

    async def _run(self) -> AsyncIterator[bytes]:
        try:
            for chunk in self._chunks:
                if self._trace is not None and _has_content(chunk):
                    self._trace.mark_first_content()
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
