from typing import Any

from fastapi import APIRouter, Request

from app.gateway.auth import Authenticator

router = APIRouter(prefix="/v1")


@router.get("/models")
async def list_models(request: Request) -> dict[str, Any]:
    auth: Authenticator = request.app.state.auth
    key = await auth.authenticate(request.headers.get("authorization"))
    aliases = request.app.state.pipeline.cfg.model_aliases
    return {
        "object": "list",
        "data": [
            {"id": alias, "object": "model", "created": 0, "owned_by": "prism"}
            for alias in key.allowlist
            if alias in aliases
        ],
    }
