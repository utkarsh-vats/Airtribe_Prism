from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from app.errors import PrismError, validation_handler
from app.gateway.auth import check_allowlist, hash_key, parse_bearer
from app.gateway.pipeline import Pipeline
from app.gateway.streaming import HEADERS as STREAM_HEADERS
from app.gateway.streaming import RelayResponse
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
async def chat_completions(body: ChatBody, request: Request) -> Response:
    state = request.app.state
    authz = request.headers.get("authorization")
    trace = RequestTrace(body.model, body.stream, fingerprint=_fingerprint(authz))
    try:
        # Order per DESIGN §5: body validated by FastAPI, then auth, allowlist, rate limit.
        key = await state.auth.authenticate(authz)
        trace.key = key
        check_allowlist(key, body.model)
        await state.limiter.check(key.id, key.rpm)
        req = ChatRequest(
            body.model,
            [m.model_dump(exclude_unset=True) for m in body.messages],
            dict(body.model_extra or {}),
        )
        pipeline: Pipeline = state.pipeline
        if body.stream:
            plan = await pipeline.stream(
                body.model, req, key, trace, lambda status, err: _finish(state, trace, status, err)
            )
        else:
            result = await pipeline.complete(body.model, req, key, trace)
    except PrismError as exc:
        exc.headers["x-prism-request-id"] = trace.request_id
        state.usage.enqueue(build_event(trace, status_for_error(exc), exc.code or exc.error_type))
        raise
    except Exception:
        state.usage.enqueue(build_event(trace, "upstream_error", "internal_error"))
        raise
    if body.stream:
        return RelayResponse(
            plan.body,
            media_type="text/event-stream",
            headers={
                **STREAM_HEADERS,
                "x-prism-provider": plan.provider,
                "x-prism-cache": plan.cache,
                **({"x-prism-cache-store": "deferred"} if plan.cache == "miss" else {}),
                **({"x-prism-route": plan.route} if plan.route else {}),
                "x-prism-fallback": "true" if plan.fallback else "false",
                **_adjusted(trace),
                "x-prism-request-id": plan.request_id,
            },
        )
    state.usage.enqueue(build_event(trace, "cache_hit" if result.cache == "hit" else "ok"))
    return JSONResponse(
        result.body,
        headers={
            "x-prism-provider": result.provider,
            "x-prism-cache": result.cache,
            **({"x-prism-cache-store": result.cache_store} if result.cache_store else {}),
            **({"x-prism-route": result.route} if result.route else {}),
            **({"x-prism-escalated": "true"} if result.escalated else {}),
            "x-prism-fallback": "true" if result.fallback else "false",
            **_adjusted(trace),
            "x-prism-cost-usd": format_usd(result.cost),
            "x-prism-request-id": result.request_id,
        },
    )


def _adjusted(trace: RequestTrace) -> dict[str, str]:
    n = trace.max_tokens_adjusted
    return {"x-prism-max-tokens-adjusted": str(n)} if n else {}


def _finish(state: Any, trace: RequestTrace, status: str, error_type: str | None) -> None:
    state.usage.enqueue(build_event(trace, status, error_type))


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
