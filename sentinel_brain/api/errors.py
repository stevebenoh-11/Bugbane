"""The documented error envelope (docs/API.md "Errors") for every non-2xx response:

{"error": {"code": "not_found", "message": "...", "details": {}}}
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger(__name__)

STATUS_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthenticated",
    403: "forbidden",
    404: "not_found",
    405: "bad_request",
    409: "conflict",
    410: "gone",
    413: "bad_request",
    415: "bad_request",
    422: "validation_error",
    429: "rate_limited",
    501: "not_implemented",
    503: "dependency_unavailable",
}


class ApiError(Exception):
    """Raise from a route to answer with a specific status and documented error code."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details: dict[str, Any] = dict(details or {})


def error_body(code: str, message: str, details: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": dict(details or {})}}


def error_response(
    status: int,
    code: str,
    message: str,
    details: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content=error_body(code, message, details),
        headers=dict(headers) if headers else None,
    )


def code_for_status(status: int) -> str:
    if status in STATUS_CODES:
        return STATUS_CODES[status]
    return "internal_error" if status >= 500 else "bad_request"


def _default_message(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "error"


def _field_errors(exc: RequestValidationError) -> list[dict[str, Any]]:
    """Only JSON-safe parts of pydantic's errors (no `input`/`ctx`, which may hold arbitrary
    objects or echo secrets back)."""
    out: list[dict[str, Any]] = []
    for err in exc.errors():
        loc = err.get("loc", ())
        out.append(
            {
                "loc": [p if isinstance(p, int | str) else str(p) for p in loc],
                "msg": str(err.get("msg", "")),
                "type": str(err.get("type", "")),
            }
        )
    return out


# Starlette types handlers as (Request, Exception); each re-checks the type it is registered for.
async def _api_error_handler(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, ApiError):
        raise exc
    return error_response(exc.status, exc.code, exc.message, exc.details)


async def _http_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):
        raise exc
    detail = exc.detail
    message = detail if isinstance(detail, str) and detail else _default_message(exc.status_code)
    details: dict[str, Any] = detail if isinstance(detail, dict) else {}
    return error_response(
        exc.status_code, code_for_status(exc.status_code), message, details, exc.headers
    )


async def _validation_handler(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):
        raise exc
    return error_response(
        422, "validation_error", "request validation failed", {"errors": _field_errors(exc)}
    )


async def _unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
    log.error("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    return error_response(500, "internal_error", "internal server error")


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_exception_handler(Exception, _unhandled_handler)
