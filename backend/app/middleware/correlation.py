"""
OpsPilot – Request & Correlation ID Middleware
==============================================
Generates or propagates ``X-Request-ID`` and ``X-Correlation-ID`` headers,
binds them into ``structlog.contextvars`` for the duration of the HTTP request,
and emits structured request completion logs without logging sensitive headers.
"""

from __future__ import annotations

import re
import time
from uuid import uuid4

import structlog
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response
from structlog.contextvars import bind_contextvars, clear_contextvars

logger = structlog.get_logger(__name__)
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


def safe_request_id(value: str | None) -> str:
    """Keep caller supplied IDs useful without admitting log control characters or huge values."""
    candidate = (value or "").strip()
    return candidate if SAFE_ID.fullmatch(candidate) else str(uuid4())


class CorrelationIDMiddleware(BaseHTTPMiddleware):
    """Attach request/correlation IDs to logs and HTTP response headers."""

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        request_id = safe_request_id(request.headers.get("X-Request-ID"))
        supplied_correlation = request.headers.get("X-Correlation-ID")
        correlation_id = safe_request_id(supplied_correlation) if supplied_correlation else request_id

        request.state.request_id = request_id
        request.state.correlation_id = correlation_id

        clear_contextvars()
        bind_contextvars(
            request_id=request_id,
            correlation_id=correlation_id,
            http_method=request.method,
            http_path=request.url.path,
        )

        start_time = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.exception("Unhandled exception during HTTP request", duration_ms=duration_ms)
            clear_contextvars()
            raise

        duration_ms = round((time.perf_counter() - start_time) * 1000, 2)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Correlation-ID"] = correlation_id

        logger.info(
            "HTTP request completed",
            status_code=response.status_code,
            duration_ms=duration_ms,
        )
        clear_contextvars()
        return response
