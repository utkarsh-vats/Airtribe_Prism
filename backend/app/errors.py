from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class PrismError(Exception):
    """An error that maps to an OpenAI-style error envelope."""

    status_code = 500
    error_type = "server_error"
    code: str | None = None

    def __init__(self, message: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.headers = headers or {}

    def envelope(self) -> dict[str, Any]:
        return {"error": {"message": self.message, "type": self.error_type, "code": self.code}}


class InvalidRequestError(PrismError):
    status_code = 400
    error_type = "invalid_request_error"


class AuthenticationError(PrismError):
    status_code = 401
    error_type = "authentication_error"
    code = "invalid_api_key"


class ModelNotAllowedError(PrismError):
    status_code = 403
    error_type = "permission_error"
    code = "model_not_allowed"


class NotFoundError(PrismError):
    status_code = 404
    error_type = "not_found_error"


class ConflictError(PrismError):
    status_code = 409
    error_type = "invalid_request_error"
    code = "conflict"


class BudgetExceededError(PrismError):
    status_code = 402
    error_type = "insufficient_quota"
    code = "budget_exceeded"


class RequestTooLargeError(PrismError):
    status_code = 413
    error_type = "invalid_request_error"
    code = "request_too_large"


class RateLimitError(PrismError):
    status_code = 429
    error_type = "rate_limit_error"
    code = "rate_limit_exceeded"


class ServiceUnavailableError(PrismError):
    status_code = 503
    error_type = "server_error"
    code = "service_unavailable"


class UpstreamError(PrismError):
    status_code = 502
    error_type = "upstream_error"
    code = "upstream_error"


def _response(exc: PrismError) -> JSONResponse:
    return JSONResponse(exc.envelope(), status_code=exc.status_code, headers=exc.headers)


async def _prism_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, PrismError)
    return _response(exc)


async def validation_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    first = exc.errors()[0] if exc.errors() else {}
    where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
    msg = f"{where}: {first.get('msg', 'invalid request')}" if where else "invalid request"
    return _response(InvalidRequestError(msg))


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(PrismError, _prism_handler)
    app.add_exception_handler(RequestValidationError, validation_handler)
