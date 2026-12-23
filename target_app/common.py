"""Shared lifecycle, structured telemetry and bounded service communication."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from secrets import compare_digest, token_hex
from time import perf_counter
from typing import Any
from uuid import uuid4

import asyncpg  # type: ignore[import-untyped]
import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from opentelemetry.trace import Span, SpanKind, StatusCode
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Match

from target_app.database import open_pool
from target_app.faults import FaultKind, FaultRegistry, control_router
from target_app.telemetry import Telemetry, result

TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})")
REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,80}")
SAFE_ERROR = re.compile(r"[A-Za-z0-9_. -]{1,64}")
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


@dataclass(frozen=True)
class Trace:
    request_id: str
    trace_id: str
    span_id: str
    flags: str
    tracestate: str | None = None

    @property
    def traceparent(self) -> str:
        return f"00-{self.trace_id}-{self.span_id}-{self.flags}"

    def headers(self) -> dict[str, str]:
        headers = {"x-request-id": self.request_id, "traceparent": self.traceparent}
        if self.tracestate:
            headers["tracestate"] = self.tracestate
        return headers

    def with_span(self, span: Span) -> Trace:
        context = span.get_span_context()
        if not context.is_valid:
            return self
        return replace(
            self,
            trace_id=f"{context.trace_id:032x}",
            span_id=f"{context.span_id:016x}",
            flags=f"{int(context.trace_flags):02x}",
        )

    @classmethod
    def incoming(cls, request_id: str, traceparent: str, tracestate: str | None) -> Trace:
        trace = TRACEPARENT.fullmatch(traceparent)
        valid = trace is not None and int(trace[1], 16) and int(trace[2], 16)
        if tracestate and (
            len(tracestate) > 512 or not tracestate.isascii() or not tracestate.isprintable()
        ):
            tracestate = None
        allowed = REQUEST_ID.fullmatch(request_id) and not request_id.lower().startswith(
            ("ghp_", "gho_", "github_pat_", "eyj")
        )
        return cls(
            request_id if allowed else str(uuid4()),
            trace[1] if trace and valid else token_hex(16),
            token_hex(8),
            trace[3] if trace and valid else "00",
            tracestate if valid else None,
        )


current_trace: ContextVar[Trace] = ContextVar("current_trace")
NO_TELEMETRY = Telemetry()
current_signals: ContextVar[Telemetry] = ContextVar("current_signals", default=NO_TELEMETRY)
internal_header = APIKeyHeader(name="X-Target-Internal-Token", auto_error=False)


async def authorize_internal(value: str | None = Depends(internal_header)) -> None:
    token = os.getenv("TARGET_INTERNAL_TOKEN", "")
    if not token or value is None or not compare_digest(token.encode(), value.encode()):
        raise HTTPException(401, "invalid_service_credentials")


def log(
    service: str,
    route: str,
    status: int,
    error_type: str | None,
    duration_ms: float,
    *,
    operation: str = "request",
    event_id: str | None = None,
) -> None:
    trace = current_trace.get(None)
    severity = "ERROR" if status >= 500 else "WARN" if error_type else "INFO"
    body = json.dumps(
        {
            "timestamp": datetime.now(UTC).isoformat(),
            "severity": severity,
            "service": service,
            "environment": os.getenv("TARGET_ENV", "development"),
            "request_id": trace.request_id if trace else None,
            "trace_id": trace.trace_id if trace else None,
            "span_id": trace.span_id if trace else None,
            "traceparent": trace.traceparent if trace else None,
            "route": route,
            "operation": operation,
            "status_code": status,
            "error_type": error_type,
            "duration_ms": round(duration_ms, 2),
            "deployment_version": os.getenv("TARGET_VERSION", "0.2.0"),
            "event_id": event_id,
        }
    )
    print(body, flush=True)
    current_signals.get().emit(
        body, trace.trace_id if trace else None, trace.span_id if trace else None, severity
    )


def problem(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code}}, status_code=status)


def create_app(
    service: str,
    *,
    recover: Callable[[FastAPI], Coroutine[Any, Any, None]] | None = None,
    check_dependencies: Callable[[FastAPI], Awaitable[bool]] | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.db = await open_pool(service)
        telemetry = NO_TELEMETRY
        try:
            telemetry = Telemetry.from_environment(service, app.state.db)
            app.state.telemetry = telemetry
            if telemetry.logger is not None:
                signal_context = current_signals.set(telemetry)
                try:
                    log(
                        service,
                        "lifecycle/start",
                        200,
                        None,
                        0,
                        operation="deployment_started",
                        event_id=str(uuid4()),
                    )
                finally:
                    current_signals.reset(signal_context)
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(
                    max(0.2, min(2.0, float(os.getenv("TARGET_HTTP_READ_TIMEOUT", "1.2")))),
                    connect=0.3,
                    pool=0.15,
                ),
                limits=httpx.Limits(max_connections=12, max_keepalive_connections=6),
                trust_env=False,
            ) as client:
                app.state.http = client
                task = asyncio.create_task(recover(app)) if recover else None
                try:
                    yield
                finally:
                    if task is not None:
                        task.cancel()
                        with suppress(asyncio.CancelledError):
                            await task
        finally:
            await asyncio.to_thread(telemetry.shutdown)
            await app.state.db.close()

    app = FastAPI(
        title=f"OpsPilot Target {service.title()} Service", version="0.2.0", lifespan=lifespan
    )
    app.state.faults = faults = FaultRegistry(service)
    app.state.telemetry = NO_TELEMETRY
    app.include_router(control_router(faults))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = str(exc.detail)
        request.state.error_type = detail if SAFE_ERROR.fullmatch(detail) else "request_rejected"
        return problem(exc.status_code, request.state.error_type)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, _exc: RequestValidationError) -> JSONResponse:
        request.state.error_type = "invalid_request"
        return problem(422, "invalid_request")

    @app.middleware("http")
    async def observe(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        if path.startswith("/_control/"):
            return await call_next(request)
        business = not path.startswith(("/health/", "/docs", "/redoc", "/openapi.json"))
        route = next(
            (item for item in app.routes if item.matches(request.scope)[0] == Match.FULL), None
        )
        template = getattr(route, "path", "<unmatched>")
        method = request.method if request.method in HTTP_METHODS else "OTHER"
        incoming = request.headers.get("traceparent", "")
        trace = Trace.incoming(
            request.headers.get("x-request-id", ""), incoming, request.headers.get("tracestate")
        )
        parent = {"traceparent": incoming}
        if trace.tracestate:
            parent["tracestate"] = trace.tracestate
        telemetry: Telemetry = app.state.telemetry if business else NO_TELEMETRY
        with telemetry.span(
            f"{method} {template}",
            SpanKind.SERVER,
            {"http.request.method": method, "http.route": template},
            parent=parent,
        ) as span:
            trace = trace.with_span(span)
            context = current_trace.set(trace)
            signal_context = current_signals.set(telemetry)
            started = perf_counter()
            telemetry.active_requests.add(1)
            try:
                try:
                    if business:
                        await faults.apply(request.method)
                    response = await call_next(request)
                    if business:
                        await faults.delay_response()
                except HTTPException as exc:
                    response = await http_error(request, exc)
                except (TimeoutError, asyncpg.PostgresConnectionError, OSError):
                    request.state.error_type = "database_unavailable"
                    response = problem(503, "database_unavailable")
                except Exception:
                    request.state.error_type = "internal_error"
                    response = problem(500, "internal_error")
                response.headers["X-Request-ID"] = trace.request_id
                response.headers["traceparent"] = trace.traceparent
                status = response.status_code
                elapsed = perf_counter() - started
                result(span, status)
                telemetry.record_request(method, template, status, elapsed)
                log(
                    service,
                    template,
                    status,
                    getattr(
                        request.state, "error_type", f"http_{status}" if status >= 400 else None
                    ),
                    elapsed * 1000,
                    operation=method,
                )
                return response
            finally:
                telemetry.active_requests.add(-1)
                current_signals.reset(signal_context)
                current_trace.reset(context)

    @app.get("/health/live", tags=["Health"])
    async def live() -> dict[str, str]:
        return {"service": service, "state": "healthy"}

    @app.get("/health/ready", tags=["Health"])
    async def ready() -> JSONResponse:
        if faults.is_active(FaultKind.UNAVAILABLE) or faults.is_active(FaultKind.DATABASE_TIMEOUT):
            return JSONResponse({"service": service, "state": "unavailable"}, status_code=503)
        try:
            async with app.state.db.acquire(timeout=0.3) as db:
                await db.execute("SELECT 1", timeout=0.3)
        except (AttributeError, TimeoutError, asyncpg.PostgresError, OSError):
            return JSONResponse({"service": service, "state": "unavailable"}, status_code=503)
        impaired = faults.active() is not None
        if check_dependencies is not None:
            impaired = impaired or not await check_dependencies(app)
        return JSONResponse({"service": service, "state": "degraded" if impaired else "healthy"})

    return app


class DependencyError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def dependency(
    app: FastAPI, service: str, method: str, path: str, payload: dict[str, Any] | None = None
) -> httpx.Response:
    """Send one attempt per workflow step. Durable backoff schedules any retry."""
    telemetry = current_signals.get()
    started = perf_counter()
    outcome = "ok"
    with telemetry.span(
        f"{method} {service}",
        SpanKind.CLIENT,
        {"server.address": service, "http.request.method": method},
    ) as span:
        try:
            if app.state.faults.is_active(FaultKind.DEPENDENCY_TIMEOUT):
                await asyncio.sleep(0.05)
                raise DependencyError("dependency_timeout")
            base = os.getenv(f"TARGET_{service.upper()}_URL", f"http://{service}:8080")
            headers = current_trace.get().with_span(span).headers()
            headers["X-Target-Internal-Token"] = os.getenv("TARGET_INTERNAL_TOKEN", "")
            response: httpx.Response = await app.state.http.request(
                method, f"{base}{path}", json=payload, headers=headers
            )
            result(span, response.status_code)
            if response.status_code >= 500 or response.status_code in {408, 429}:
                raise DependencyError("dependency_unavailable")
            if not response.is_success:
                outcome = "rejected"
            return response
        except (DependencyError, httpx.RequestError) as exc:
            outcome = "error"
            span.set_status(StatusCode.ERROR)
            code = (
                exc.code
                if isinstance(exc, DependencyError)
                else (
                    "dependency_timeout"
                    if isinstance(exc, httpx.TimeoutException)
                    else "dependency_unavailable"
                )
            )
            if code == "dependency_timeout":
                telemetry.timeouts.add(1, {"dependency": service})
            if isinstance(exc, DependencyError):
                raise
            raise DependencyError(code) from exc
        finally:
            telemetry.dependency_duration.record(
                perf_counter() - started, {"dependency": service, "outcome": outcome}
            )
