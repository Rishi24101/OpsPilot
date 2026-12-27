"""
OpsPilot – Celery 5.x Application Configuration
===============================================
Configures Celery with Redis 7 exclusively as both message broker and result
backend per Phase 00 ADR-001 (RabbitMQ excluded from scope).

Reliability & Security Defaults
-------------------------------
- Strict JSON serialization (never pickle, eliminating deserialization RCE risks).
- UTC timestamps enabled across beat and worker tasks.
- Late acknowledgements (``task_acks_late=True``) + ``task_reject_on_worker_lost=True``
  prevent silent task drops on worker crashes.
- Default soft/hard task execution timeouts prevent runaway workers.
- Queue routing prepared for Phase 03–08 pipelines while keeping Phase 01
  scoped strictly to worker connectivity and demonstration tasks.
"""

from __future__ import annotations

from celery import Celery

from app.core.config import get_settings


def create_celery_app() -> Celery:
    """Instantiate and configure the Celery application from Settings."""
    settings = get_settings()

    app = Celery(
        "opspilot_workers",
        broker=settings.REDIS_URL,
        backend=settings.REDIS_URL,
        include=[
            "app.workers.tasks_demo",
            "app.workers.tasks_telemetry",
            "app.workers.tasks_anomaly",
            "app.workers.tasks_incident",
            "app.workers.tasks_investigation",
        ],
    )

    app.conf.update(
        # Serialization (never allow pickle)
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        # Timezone
        enable_utc=True,
        timezone="UTC",
        # Broker & Reliability
        broker_connection_retry_on_startup=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        result_expires=3600,
        # Default execution bounds
        task_soft_time_limit=90,
        task_time_limit=120,
        # Queue topology (Phase 00 backend-architecture.md §2)
        task_default_queue="default",
        beat_schedule={
            "schedule-anomaly-detection": {
                "task": "app.workers.tasks_anomaly.schedule_detection",
                "schedule": 20.0,
                "options": {"expires": 18},
            },
            "schedule-incident-ingestion": {
                "task": "app.workers.tasks_incident.schedule",
                "schedule": 20.0,
                "options": {"expires": 18},
            },
            "deliver-incident-notifications": {
                "task": "app.workers.tasks_incident.deliver_notifications",
                "schedule": 10.0,
                "options": {"expires": 9},
            },
        },
        task_routes={
            "app.workers.tasks_demo.*": {"queue": "default"},
            "app.workers.tasks_telemetry.*": {"queue": "telemetry_ingest"},
            "app.workers.tasks_anomaly.train_model": {"queue": "anomaly_training"},
            "app.workers.tasks_anomaly.*": {"queue": "anomaly_queue"},
            "app.workers.tasks_incident.*": {"queue": "default"},
            "app.workers.tasks_investigation.high_priority": {"queue": "investigation_high"},
            "app.workers.tasks_investigation.*": {"queue": "investigation_default"},
            "app.workers.tasks_remediation.*": {"queue": "remediation_exec"},
        },
    )
    return app


celery_app: Celery = create_celery_app()
