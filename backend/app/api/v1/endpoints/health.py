"""
OpsPilot – Health Check Endpoints
===================================
Provides Kubernetes / Docker Compose health probes at the application root:

  GET /health        – Liveness shorthand alias
  GET /health/live   – Liveness probe (process event loop responsive)
  GET /health/ready  – Readiness probe (live PostgreSQL SELECT 1 + Redis PING)

No secrets or connection strings are ever exposed in responses.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, Response

from app.core.config import get_settings
from app.schemas.common import DependencyStatus, HealthStatus, ReadinessStatus

logger = structlog.get_logger(__name__)
router = APIRouter(tags=["Health"])

DependencyCheckFn = Callable[[], Awaitable[DependencyStatus]]
_dependency_checks: dict[str, DependencyCheckFn] = {}


def register_dependency_check(name: str, check_fn: DependencyCheckFn) -> None:
    """Register (or replace) a named async readiness check function."""
    _dependency_checks[name] = check_fn


def clear_dependency_checks() -> None:
    """Clear registered checks (used during shutdown or test teardown)."""
    _dependency_checks.clear()


async def _collect_dependency_statuses() -> list[DependencyStatus]:
    """Run all registered async dependency checks concurrently."""
    if not _dependency_checks:
        return [
            DependencyStatus(
                name="postgresql",
                status="not_initialized",
                detail="PostgreSQL health check not registered.",
            ),
            DependencyStatus(
                name="redis",
                status="not_initialized",
                detail="Redis health check not registered.",
            ),
        ]

    names = list(_dependency_checks.keys())
    coros = [_dependency_checks[name]() for name in names]
    results = await asyncio.gather(*coros, return_exceptions=True)

    statuses: list[DependencyStatus] = []
    for name, outcome in zip(names, results):
        if isinstance(outcome, DependencyStatus):
            statuses.append(outcome)
        else:
            logger.error("Health check raised unexpected error", dependency=name)
            statuses.append(
                DependencyStatus(
                    name=name,
                    status="unavailable",
                    detail=f"{name} health check failed.",
                )
            )
    return statuses


@router.get(
    "/health",
    response_model=HealthStatus,
    summary="Liveness check",
    description="Returns HTTP 200 when the API process is alive and accepting requests.",
)
async def health() -> HealthStatus:
    """Combined liveness check – shorthand alias for /health/live."""
    settings = get_settings()
    return HealthStatus(
        status="ok",
        app=settings.APP_NAME,
        version=settings.APP_VERSION,
        environment=settings.APP_ENV,
        timestamp=datetime.now(tz=UTC),
    )


@router.get(
    "/health/live",
    response_model=HealthStatus,
    summary="Kubernetes liveness probe",
    description="Returns HTTP 200 as long as the Python event loop is running.",
)
async def liveness() -> HealthStatus:
    """Liveness probe – confirms the process event loop is responsive."""
    settings = get_settings()
    return HealthStatus(
        status="alive",
        app=settings.APP_NAME,
        version=settings.APP_VERSION,
        environment=settings.APP_ENV,
        timestamp=datetime.now(tz=UTC),
    )


@router.get(
    "/health/ready",
    response_model=ReadinessStatus,
    summary="Kubernetes readiness probe",
    description=(
        "Checks PostgreSQL and Redis outside standalone demo mode. "
        "Returns HTTP 200 only when all required dependencies report 'ok'; "
        "returns HTTP 503 otherwise."
    ),
    responses={
        200: {"description": "All dependencies healthy – service ready."},
        503: {"description": "One or more dependencies unavailable – service not ready."},
    },
)
async def readiness(response: Response) -> ReadinessStatus:
    """Readiness probe executing live PostgreSQL and Redis connectivity checks."""
    settings = get_settings()
    deps = await _collect_dependency_statuses()
    is_ready = settings.APP_ENV == "demo" or (bool(deps) and all(d.status == "ok" for d in deps))

    if not is_ready:
        response.status_code = 503
        logger.debug("Readiness probe: not ready", dependencies=[d.model_dump() for d in deps])
    else:
        logger.debug("Readiness probe: ready")

    return ReadinessStatus(
        status="ok" if is_ready else "not_ready",
        app=settings.APP_NAME,
        version=settings.APP_VERSION,
        environment=settings.APP_ENV,
        timestamp=datetime.now(tz=UTC),
        dependencies=deps,
        ready=is_ready,
    )
