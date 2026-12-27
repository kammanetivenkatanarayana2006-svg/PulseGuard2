"""Standard API error envelope helpers.

Handlers in this module intentionally return only the approved
``code`` and ``message`` fields. They never echo request bodies,
validation input, database exceptions, stack traces, or secrets.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(Exception):
    """An application error that can be rendered in the standard envelope."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.headers = headers


def _error_response(
    status_code: int, code: str, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
        headers=headers,
    )


_STATUS_CODES = {
    401: "invalid_token",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "validation_failed",
    429: "rate_limit_exceeded",
    500: "internal_error",
    503: "database_unavailable",
}


async def _api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
    return _error_response(exc.status_code, exc.code, exc.message, exc.headers)


async def _validation_error_handler(
    _request: Request, _exc: RequestValidationError
) -> JSONResponse:
    return _error_response(422, "validation_failed", "Request validation failed.")


async def _http_error_handler(
    _request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    if isinstance(exc.detail, dict) and "error" in exc.detail:
        return _error_response(
            exc.status_code,
            str(exc.detail["error"].get("code", "http_error")),
            str(exc.detail["error"].get("message", "Request failed.")),
        )
    code = _STATUS_CODES.get(exc.status_code, "http_error")
    message = exc.detail if isinstance(exc.detail, str) else "Request failed."
    return _error_response(exc.status_code, code, message)


def _unhandled_error_handler(_request: Request, _exc: Exception) -> JSONResponse:
    # Last-resort envelope for unexpected errors: never leak exception
    # text, stack traces, or request data to clients. (Starlette's
    # ServerErrorMiddleware still logs and re-raises server-side.)
    return _error_response(500, "internal_error", "Internal server error.")


def register_error_handlers(application: FastAPI) -> None:
    """Register the standard envelope handlers on ``application``."""

    application.add_exception_handler(ApiError, _api_error_handler)  # type: ignore[arg-type]
    application.add_exception_handler(RequestValidationError, _validation_error_handler)
    application.add_exception_handler(StarletteHTTPException, _http_error_handler)
    application.add_exception_handler(Exception, _unhandled_error_handler)


__all__ = ["ApiError", "register_error_handlers"]
