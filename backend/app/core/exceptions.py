"""
OpsPilot – Custom Exception Hierarchy & RFC 7807 Handlers
==========================================================
Defines domain exceptions and centralized FastAPI exception handlers returning
consistent RFC 7807 Problem Details JSON (``ErrorDetail``).

Internal stack traces and raw driver strings are logged server-side and NEVER
exposed in production HTTP responses.
"""

from __future__ import annotations

from typing import Any

import structlog
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import get_settings

logger = structlog.get_logger(__name__)


class OpsPilotError(Exception):
    """Root exception for all application-specific errors."""

    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    title: str = "Internal Server Error"
    error_type: str = "about:blank"

    def __init__(self, message: str, detail: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(message={self.message!r})"


class ConfigurationError(OpsPilotError):
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    title = "Configuration Error"


class DatabaseError(OpsPilotError):
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
    title = "Database Error"


class ExternalServiceError(OpsPilotError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    title = "Service Unavailable"


class NotFoundError(OpsPilotError):
    status_code = status.HTTP_404_NOT_FOUND
    title = "Not Found"


class ConflictError(OpsPilotError):
    status_code = status.HTTP_409_CONFLICT
    title = "Conflict"


class ValidationError(OpsPilotError):
    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    title = "Unprocessable Entity"


class AuthenticationError(OpsPilotError):
    status_code = status.HTTP_401_UNAUTHORIZED
    title = "Unauthorized"


class AuthorizationError(OpsPilotError):
    status_code = status.HTTP_403_FORBIDDEN
    title = "Forbidden"


class InactiveUserError(AuthenticationError):
    status_code = status.HTTP_401_UNAUTHORIZED
    title = "Unauthorized"


class TenantViolationError(AuthorizationError):
    status_code = status.HTTP_403_FORBIDDEN
    title = "Forbidden"


def _build_problem_response(
    *,
    request: Request,
    status_code: int,
    title: str,
    detail: str,
    error_type: str = "about:blank",
    extra: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    from app.schemas.common import ErrorDetail

    body = ErrorDetail(
        type=error_type,
        title=title,
        status=status_code,
        detail=detail,
        instance=request.url.path,
        extra=extra,
    )
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(),
        headers=headers,
        media_type="application/problem+json",
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register unified RFC 7807 exception handlers on the FastAPI app."""

    @app.exception_handler(OpsPilotError)
    async def _opspilot_error_handler(
        request: Request,
        exc: OpsPilotError,
    ) -> JSONResponse:
        headers: dict[str, str] | None = None
        if isinstance(exc, AuthenticationError):
            headers = {"WWW-Authenticate": "Bearer"}

        settings = get_settings()
        detail_msg = exc.message
        if exc.status_code >= 500 and settings.is_production:
            detail_msg = "An internal server error occurred."

        logger.warning(
            "Handled application error",
            error_type=type(exc).__name__,
            status_code=exc.status_code,
            error_detail=exc.detail,
        )
        return _build_problem_response(
            request=request,
            status_code=exc.status_code,
            title=exc.title,
            detail=detail_msg,
            error_type=exc.error_type,
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        sanitized_errors = [
            {
                "loc": list(err.get("loc", ())),
                "msg": str(err.get("msg", "Invalid value")),
                "type": str(err.get("type", "validation_error")),
            }
            for err in exc.errors()
        ]
        return _build_problem_response(
            request=request,
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            title="Validation Error",
            detail="Request validation failed.",
            extra={"errors": sanitized_errors},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        return _build_problem_response(
            request=request,
            status_code=exc.status_code,
            title="HTTP Error",
            detail=str(exc.detail),
            headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(
        request: Request,
        exc: Exception,
    ) -> JSONResponse:
        logger.error(
            "Unhandled server exception",
            error_type=type(exc).__name__,
            exc_info=exc,
        )
        return _build_problem_response(
            request=request,
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            title="Internal Server Error",
            detail="An unexpected internal error occurred.",
        )
