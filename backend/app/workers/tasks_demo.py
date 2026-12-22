"""
OpsPilot – Demonstration Celery Task & Worker Health Helper
=============================================================
Provides a deterministic, idempotent Phase 01 demonstration task used to verify
Redis broker connectivity, Celery worker task execution, structured logging,
retry behavior, and timeouts without implementing future incident tasks.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import structlog

from app.core.exceptions import ExternalServiceError
from app.workers.celery_app import celery_app

logger = structlog.get_logger(__name__)


@celery_app.task(
    name="app.workers.tasks_demo.demo_ping",
    bind=True,
    autoretry_for=(ExternalServiceError, OSError),
    retry_backoff=True,
    retry_kwargs={"max_retries": 3},
    soft_time_limit=15,
    time_limit=30,
)
def demo_ping(
    self: Any, *, echo: str = "pong", correlation_id: str | None = None
) -> dict[str, Any]:
    """
    Idempotent Phase 01 demonstration task confirming Celery worker execution.

    Performs no destructive database writes and produces identical output shape
    regardless of how many times it is retried or re-run with the same inputs.
    """
    task_id = getattr(getattr(self, "request", None), "id", None) or "eager-local"
    retries = getattr(getattr(self, "request", None), "retries", 0)

    logger.info(
        "Executing Phase 01 demonstration Celery task",
        task_name="app.workers.tasks_demo.demo_ping",
        task_id=task_id,
        retries=retries,
        correlation_id=correlation_id,
    )

    return {
        "status": "ok",
        "task_id": task_id,
        "echo": echo,
        "correlation_id": correlation_id,
        "retries": retries,
        "timestamp": datetime.now(tz=UTC).isoformat(),
    }


def verify_celery_worker(timeout: float = 2.0) -> dict[str, Any]:
    """
    Actively ping running Celery workers over the Redis broker to verify worker
    availability. Returns parsed worker responses or raises ExternalServiceError.
    """
    try:
        responses = celery_app.control.ping(timeout=timeout)
    except Exception as exc:
        logger.error("Celery worker ping failed", error=type(exc).__name__)
        raise ExternalServiceError("Unable to ping Celery workers.") from exc

    if not responses:
        raise ExternalServiceError("No active Celery workers responded to ping.")
    return {"status": "ok", "workers": responses}
