from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.errors import InvalidRequestError
from app.gateway.auth import Authenticator, check_allowlist
from app.gateway.pipeline import Pipeline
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
    # Order per DESIGN §5: body validated by FastAPI, then auth, then allowlist.
    auth: Authenticator = request.app.state.auth
    key = await auth.authenticate(request.headers.get("authorization"))
    check_allowlist(key, body.model)
    if body.stream:
        raise InvalidRequestError("Streaming is not supported yet")
    pipeline: Pipeline = request.app.state.pipeline
    req = ChatRequest(
        body.model,
        [m.model_dump(exclude_unset=True) for m in body.messages],
        dict(body.model_extra or {}),
    )
    result = await pipeline.complete(body.model, req)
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
