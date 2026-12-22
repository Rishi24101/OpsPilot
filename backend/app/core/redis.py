"""
OpsPilot – Async Redis 7 Client & Readiness Check
================================================
Manages the FastAPI application's async Redis connection pool (ADR-001).
Celery workers manage their own Redis broker/result connections independently.
"""

from __future__ import annotations

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings, get_settings
from app.core.exceptions import ExternalServiceError
from app.schemas.common import DependencyStatus

logger = structlog.get_logger(__name__)

_redis_client: Redis | None = None


def init_redis_client(
    settings: Settings | None = None,
    *,
    redis_url: str | None = None,
) -> Redis:
    """Initialize process-scoped async Redis client."""
    global _redis_client
    if _redis_client is None:
        active_settings = settings or get_settings()
        url = redis_url or active_settings.REDIS_URL
        _redis_client = Redis.from_url(
            url,
            decode_responses=True,
            socket_connect_timeout=2.0,
            socket_timeout=2.0,
        )
        logger.info("Async Redis client initialized")
    return _redis_client


def get_redis_client() -> Redis:
    """Return active async Redis client, lazily initializing if necessary."""
    if _redis_client is None:
        return init_redis_client()
    return _redis_client


async def close_redis_client() -> None:
    """Gracefully close the async Redis client and release pooled sockets."""
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
        logger.info("Async Redis client closed")
    _redis_client = None


async def verify_redis_connection(client: Redis | None = None) -> bool:
    """Execute Redis ``PING`` to confirm live connectivity."""
    target_client = client or get_redis_client()
    try:
        pong = await target_client.ping()
        return bool(pong)
    except (RedisError, OSError) as exc:
        logger.error("Redis connectivity check failed", error=type(exc).__name__)
        raise ExternalServiceError("Unable to connect to Redis.") from exc


async def check_redis_health(client: Redis | None = None) -> DependencyStatus:
    """Return sanitized Redis ``DependencyStatus`` for readiness probes."""
    try:
        ok = await verify_redis_connection(client=client)
        if ok:
            return DependencyStatus(name="redis", status="ok")
        return DependencyStatus(
            name="redis",
            status="unavailable",
            detail="Redis PING check returned false.",
        )
    except ExternalServiceError:
        return DependencyStatus(
            name="redis",
            status="unavailable",
            detail="Redis is unreachable.",
        )
