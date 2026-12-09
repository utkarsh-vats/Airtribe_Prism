"""Body-size guard (DESIGN §4/§12): 413 before any parsing, for sized and chunked bodies."""

from collections.abc import Callable
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.errors import RequestTooLargeError


class BodyLimitMiddleware:
    """Pure ASGI. `limit` is read per request so the config can be loaded after app creation."""

    def __init__(self, app: ASGIApp, limit: Callable[[Scope], int]) -> None:
        self.app = app
        self._limit = limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = self._limit(scope)
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None:
            if declared.isdigit() and int(declared) > limit:
                await self._reject(scope, receive, send, limit)
                return
            await self.app(scope, receive, send)
            return
        # No Content-Length (chunked): buffer up to the limit, then replay.
        buffered: list[Message] = []
        size = 0
        while True:
            message = await receive()
            buffered.append(message)
            if message["type"] != "http.request":  # disconnect
                break
            size += len(message.get("body", b""))
            if size > limit:
                await self._reject(scope, receive, send, limit)
                return
            if not message.get("more_body", False):
                break
        replay = iter(buffered)

        async def replayed() -> Message:
            return next(replay, None) or await receive()  # type: ignore[return-value]

        await self.app(scope, replayed, send)

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        from fastapi.responses import JSONResponse

        exc = RequestTooLargeError(f"Request body exceeds {limit} bytes")
        response: Any = JSONResponse(exc.envelope(), status_code=exc.status_code)
        await response(scope, receive, send)
