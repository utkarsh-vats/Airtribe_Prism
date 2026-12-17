import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import structlog

from app.config import ProviderConfig
from app.providers.base import (
    ChatChunk,
    ChatRequest,
    ChatResponse,
    ErrorKind,
    ProviderError,
    Usage,
)

log = structlog.get_logger()


def _usage(raw: Any) -> Usage | None:
    if not isinstance(raw, dict):
        return None
    try:
        return Usage(int(raw["prompt_tokens"]), int(raw["completion_tokens"]))
    except KeyError, TypeError, ValueError:
        return None


def _in_band_error(data: dict[str, Any]) -> bool:
    """An upstream error sent as a normal-looking chunk (`{"error": ...}` / finish_reason error)."""
    if data.get("error"):
        return True
    choices = data.get("choices")
    return isinstance(choices, list) and any(
        isinstance(c, dict) and c.get("finish_reason") == "error" for c in choices
    )


def _status_error(status: int) -> ProviderError:
    if status == 408:
        return ProviderError(ErrorKind.TIMEOUT, status, "provider timed out (408)")
    if status in (503, 404):
        return ProviderError(ErrorKind.DOWN, status, f"provider unavailable ({status})")
    if status == 429:
        return ProviderError(ErrorKind.RATE_LIMITED, status, "provider rate limited")
    if status >= 500:
        return ProviderError(ErrorKind.TRANSIENT, status, f"provider error ({status})")
    return ProviderError(ErrorKind.CLIENT, status, f"provider rejected the request ({status})")


def _transport_error(exc: httpx.HTTPError) -> ProviderError:
    if isinstance(exc, httpx.TimeoutException):
        return ProviderError(ErrorKind.TIMEOUT, None, "provider timed out")
    if isinstance(exc, httpx.ConnectError):
        return ProviderError(ErrorKind.DOWN, None, "provider unreachable")
    return ProviderError(ErrorKind.TRANSIENT, None, "provider connection error")


class OpenAICompatibleAdapter:
    def __init__(self, cfg: ProviderConfig, api_key: str) -> None:
        self.name = cfg.name
        t = cfg.timeouts
        self._first_byte, self._idle, self._total = t.first_byte, t.idle, t.total
        # Read waits are bounded by asyncio (first_byte / idle / total), not httpx.
        self._timeout = httpx.Timeout(t.total, connect=t.connect, read=None)
        self._client = httpx.AsyncClient(
            base_url=cfg.base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=self._timeout,
        )

    def _payload(self, req: ChatRequest, stream: bool) -> dict[str, Any]:
        body = {**req.extra, "model": req.model, "messages": req.messages, "stream": stream}
        if req.reasoning is not None:
            self._add_reasoning(body, req.reasoning)
            log.info(
                "upstream_reasoning",
                request_id=req.request_id,
                provider=self.name,
                reasoning=body.get("reasoning"),
                reasoning_effort=body.get("reasoning_effort"),
                max_tokens=body.get("max_tokens"),
                max_completion_tokens=body.get("max_completion_tokens"),
            )
        if stream:
            body["stream_options"] = {"include_usage": True}
        else:
            body.pop("stream_options", None)
        return body

    def _add_reasoning(self, body: dict[str, Any], spec: dict[str, Any]) -> None:
        """The reasoning spec in this provider's wire format; providers without one drop it.

        Gemini's OpenAI-compatible endpoint takes `reasoning_effort` but (as far as we know) has
        no equivalent of a token budget there, so a budget is dropped rather than guessed.
        """
        if not spec:
            return
        if self.name == "openrouter":
            body["reasoning"] = dict(spec)
        elif self.name == "gemini" and spec.get("effort"):
            body["reasoning_effort"] = spec["effort"]

    async def complete(self, req: ChatRequest) -> ChatResponse:
        http_req = self._client.build_request(
            "POST", "/chat/completions", json=self._payload(req, False)
        )
        try:
            async with asyncio.timeout(self._total):
                # first_byte bounds the wait for response headers; total bounds the whole call.
                resp = await asyncio.wait_for(
                    self._client.send(http_req, stream=True), self._first_byte
                )
                try:
                    await resp.aread()
                finally:
                    await resp.aclose()
        except TimeoutError:
            raise ProviderError(ErrorKind.TIMEOUT, None, "provider timed out") from None
        except httpx.HTTPError as exc:
            raise _transport_error(exc) from None
        if resp.status_code != 200:
            raise _status_error(resp.status_code)
        try:
            body = resp.json()
        except ValueError:
            raise ProviderError(ErrorKind.TRANSIENT, 200, "malformed provider response") from None
        if (
            not isinstance(body, dict)
            or _in_band_error(body)
            or not isinstance(body.get("choices"), list)
        ):
            raise ProviderError(ErrorKind.TRANSIENT, 200, "malformed provider response")
        return ChatResponse(body=body, usage=_usage(body.get("usage")))

    async def stream(self, req: ChatRequest) -> AsyncIterator[ChatChunk]:
        try:
            async with self._client.stream(
                "POST", "/chat/completions", json=self._payload(req, True)
            ) as resp:
                if resp.status_code != 200:
                    raise _status_error(resp.status_code)
                # first_byte bounds the wait for the first chunk, idle the gaps after it,
                # total the whole stream.
                deadline = asyncio.get_running_loop().time() + self._total
                lines = resp.aiter_lines().__aiter__()
                first = True
                while True:
                    try:
                        limit = self._first_byte if first else self._idle
                        remaining = deadline - asyncio.get_running_loop().time()
                        line = await asyncio.wait_for(lines.__anext__(), min(limit, remaining))
                    except StopAsyncIteration:
                        return
                    except TimeoutError:
                        raise ProviderError(
                            ErrorKind.TIMEOUT, None, "provider stream idle"
                        ) from None
                    if not line.startswith("data:"):
                        continue
                    first = False
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        return
                    try:
                        data = json.loads(payload)
                    except ValueError:
                        raise ProviderError(
                            ErrorKind.TRANSIENT, 200, "malformed provider stream"
                        ) from None
                    if not isinstance(data, dict):
                        raise ProviderError(ErrorKind.TRANSIENT, 200, "malformed provider stream")
                    if _in_band_error(data):  # handled like any mid-stream failure
                        raise ProviderError(ErrorKind.TRANSIENT, 200, "provider stream error")
                    yield ChatChunk(data=data, usage=_usage(data.get("usage")))
        except httpx.HTTPError as exc:
            raise _transport_error(exc) from None

    async def aclose(self) -> None:
        await self._client.aclose()
