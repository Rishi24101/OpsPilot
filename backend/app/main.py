"""
OpsPilot – FastAPI Application Entrypoint
==========================================
Creates, configures, and exports the FastAPI application instance.

Startup / Shutdown Lifespan
---------------------------
- Configures structured JSON logging with secret redaction
- Initializes async PostgreSQL engine (`asyncpg`) + RLS pool cleanup hook
- Initializes async Redis 7 client
- Registers live PostgreSQL & Redis readiness checks
- Registers CorrelationIDMiddleware & RFC 7807 exception handlers
- Cleanly disposes DB pool and closes Redis client on shutdown
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.endpoints.health import (
    clear_dependency_checks,
    register_dependency_check,
)
from app.api.v1.endpoints.health import router as health_router
from app.core.config import get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.redis import check_redis_health, close_redis_client, init_redis_client
from app.db.session import (
    check_postgresql_health,
    dispose_db_engine,
    init_db_engine,
)
from app.middleware.correlation import CorrelationIDMiddleware

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """FastAPI lifespan managing logging, DB pool, Redis client, and readiness checks."""
    settings = get_settings()
    settings.validate_runtime_integrations()

    configure_logging(
        log_level=settings.LOG_LEVEL,
        is_development=settings.is_development,
        json_logs=not settings.is_test,
    )

    logger.info(
        "OpsPilot API starting up",
        app=settings.APP_NAME,
        version=settings.APP_VERSION,
        environment=settings.APP_ENV,
        api_prefix=settings.API_V1_PREFIX,
    )

    if settings.APP_ENV != "demo":
        init_db_engine(settings=settings)
        init_redis_client(settings=settings)
        register_dependency_check("postgresql", check_postgresql_health)
        register_dependency_check("redis", check_redis_health)

    logger.info("OpsPilot API ready to serve requests")

    yield

    logger.info("OpsPilot API shutting down gracefully")
    clear_dependency_checks()
    await close_redis_client()
    await dispose_db_engine()
    logger.info("OpsPilot API shutdown complete")


def create_application() -> FastAPI:
    """Application factory instantiating middleware, error handlers, and routers."""
    settings = get_settings()

    app = FastAPI(
        title=settings.APP_NAME,
        description=(
            "AI-Powered Software Incident Investigation, Root Cause Analysis, "
            "and Controlled Auto-Remediation Platform.\n\n"
            "**Phase 00 Architecture:** docs/architecture/"
        ),
        version=settings.APP_VERSION,
        openapi_url=f"{settings.API_V1_PREFIX}/openapi.json",
        docs_url=f"{settings.API_V1_PREFIX}/docs",
        redoc_url=f"{settings.API_V1_PREFIX}/redoc",
        lifespan=lifespan,
    )

    register_exception_handlers(app)

    # Middleware runs in reverse registration order; register CorrelationIDMiddleware
    # after CORSMiddleware so CorrelationID wraps all CORS/route logs cleanly.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=settings.CORS_ALLOW_CREDENTIALS,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID", "X-Correlation-ID"],
        expose_headers=["X-Request-ID", "X-Correlation-ID"],
    )
    app.add_middleware(CorrelationIDMiddleware)

    app.include_router(health_router)
    if settings.APP_ENV == "demo":
        from app.demo.api import router as demo_router
        from app.demo.runtime import DemoRuntime

        app.state.demo_runtime = DemoRuntime()
        app.include_router(demo_router, prefix=settings.API_V1_PREFIX)
    else:
        from app.api.v1.router import api_v1_router

        app.include_router(api_v1_router, prefix=settings.API_V1_PREFIX)

    return app


app: FastAPI = create_application()
