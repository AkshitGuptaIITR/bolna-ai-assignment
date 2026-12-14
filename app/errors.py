import logging
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.schemas import ErrorBody, ErrorDetail, ErrorResponse

logger = logging.getLogger(__name__)

_LOC_PREFIXES = frozenset({"body", "query", "path", "header", "cookie"})
_HTTP_ERROR_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
}


def _error_response(
    status_code: int,
    *,
    code: str,
    message: str,
    details: list[ErrorDetail] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    payload = ErrorResponse(
        error=ErrorBody(
            code=code,
            message=message,
            details=details or [],
        )
    )
    return JSONResponse(status_code=status_code, content=payload.model_dump(), headers=headers)


def _format_validation_error(err: Mapping[str, Any]) -> ErrorDetail:
    loc = err.get("loc", ())
    if err.get("type") == "json_invalid":
        field = "body"
    else:
        parts = [str(part) for part in loc]
        if len(parts) > 1 and parts[0] in _LOC_PREFIXES:
            parts = parts[1:]
        field = ".".join(parts) if parts else "request"

    message = str(err.get("msg", "Invalid value")).removeprefix("Value error, ")
    return ErrorDetail(field=field, message=message)


async def validation_error(request: Request, exc: Exception) -> JSONResponse:
    """Malformed input: return 422 with clean field details and without echoing input."""
    details = (
        [_format_validation_error(err) for err in exc.errors()]
        if isinstance(exc, RequestValidationError)
        else []
    )
    logger.warning(
        "Request validation failed during %s %s (%d error(s))",
        request.method,
        request.url.path,
        len(details),
    )
    return _error_response(
        422,
        code="validation_error",
        message="Request validation failed.",
        details=details,
    )


async def http_error(request: Request, exc: Exception) -> JSONResponse:
    """HTTP error (404, 405, etc.): return the unified error envelope."""
    if not isinstance(exc, StarletteHTTPException):
        return await internal_error(request, exc)

    code = _HTTP_ERROR_CODES.get(exc.status_code, "http_error")
    if isinstance(exc.detail, str) and exc.detail:
        message = exc.detail
    else:
        try:
            message = HTTPStatus(exc.status_code).phrase
        except ValueError:
            message = "HTTP error"

    return _error_response(
        exc.status_code,
        code=code,
        message=message,
        headers=exc.headers,
    )


async def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
    """Infrastructure failure: return 503 so the provider retries (safe: invariant 1)."""
    logger.error(
        "Database unavailable during %s %s", request.method, request.url.path, exc_info=exc
    )
    return _error_response(
        503,
        code="database_unavailable",
        message="Database unavailable; retry later.",
    )


async def internal_error(request: Request, exc: Exception) -> JSONResponse:
    """Unexpected failure: log details server-side and return a safe 500 JSON payload."""
    logger.error("Unhandled exception during %s %s", request.method, request.url.path, exc_info=exc)
    return _error_response(
        500,
        code="internal_error",
        message="An unexpected error occurred.",
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register all application-wide error handlers."""
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(StarletteHTTPException, http_error)
    app.add_exception_handler(SQLAlchemyError, database_unavailable)
    app.add_exception_handler(OSError, database_unavailable)
    app.add_exception_handler(Exception, internal_error)
