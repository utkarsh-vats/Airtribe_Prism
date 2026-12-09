from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.errors import InvalidRequestError, PrismError, validation_handler
from app.gateway.auth import check_allowlist, hash_key, parse_bearer
from app.gateway.pipeline import Pipeline
from app.metering.events import RequestTrace, build_event, status_for_error
from app.money import format_usd
from app.providers.base import ChatRequest

router = APIRouter(prefix="/v1")


class Message(BaseModel):
    model_config = ConfigDict(extra="allow")

    role: str
    content: Any = None


class ChatBody(BaseModel):
    """Known fields are validated; everything else is passed through to the provider."""

    model_config = ConfigDict(extra="allow")

    model: str
    messages: list[Message] = Field(min_length=1)
    stream: bool = False


@router.post("/chat/completions")
async def chat_completions(body: ChatBody, request: Request) -> JSONResponse:
    state = request.app.state
    authz = request.headers.get("authorization")
    trace = RequestTrace(body.model, body.stream, fingerprint=_fingerprint(authz))
    try:
        # Order per DESIGN §5: body validated by FastAPI, then auth, allowlist, rate limit.
        key = await state.auth.authenticate(authz)
        trace.key = key
        check_allowlist(key, body.model)
        await state.limiter.check(key.id, key.rpm)
        if body.stream:
            raise InvalidRequestError("Streaming is not supported yet")
        req = ChatRequest(
            body.model,
            [m.model_dump(exclude_unset=True) for m in body.messages],
            dict(body.model_extra or {}),
        )
        pipeline: Pipeline = state.pipeline
        result = await pipeline.complete(body.model, req, key, trace)
    except PrismError as exc:
        exc.headers["x-prism-request-id"] = trace.request_id
        state.usage.enqueue(build_event(trace, status_for_error(exc), exc.code or exc.error_type))
        raise
    except Exception:
        state.usage.enqueue(build_event(trace, "upstream_error", "internal_error"))
        raise
    state.usage.enqueue(build_event(trace, "ok"))
    return JSONResponse(
        result.body,
        headers={
            "x-prism-provider": result.provider,
            "x-prism-cache": "miss",
            "x-prism-fallback": "true" if result.fallback else "false",
            "x-prism-cost-usd": format_usd(result.cost),
            "x-prism-request-id": result.request_id,
        },
    )


def _fingerprint(authorization: str | None) -> str | None:
    raw = parse_bearer(authorization)
    return hash_key(raw)[:12] if raw else None


async def chat_validation_handler(request: Request, exc: Exception) -> JSONResponse:
    """Body validation fails before the handler runs, so log that rejection here."""
    response = await validation_handler(request, exc)
    if request.url.path == "/v1/chat/completions" and hasattr(request.app.state, "usage"):
        authz = request.headers.get("authorization")
        trace = RequestTrace("-", fingerprint=_fingerprint(authz))
        try:
            trace.key = await request.app.state.auth.authenticate(authz)
        except PrismError:
            pass
        request.app.state.usage.enqueue(build_event(trace, "rejected_invalid", "invalid_request"))
        response.headers["x-prism-request-id"] = trace.request_id
    return response
