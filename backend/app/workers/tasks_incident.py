"""Idempotent ingestion of anomaly episodes into incidents."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select, text

from app.models.anomaly import AnomalyEvent
from app.models.incident import Incident, IncidentEvent, IncidentHistory, IncidentNotification
from app.models.telemetry import TelemetryService
from app.services.incident_notifications import RedisNotificationProvider
from app.services.incidents import correlates, fingerprint, severity
from app.workers.celery_app import celery_app
from app.workers.db import get_worker_db_session


@celery_app.task(
    name="app.workers.tasks_incident.ingest",
    autoretry_for=(OSError,),
    retry_backoff=True,
    max_retries=3,
    soft_time_limit=30,
    time_limit=40,
)
def ingest(organization_id: str, anomaly_id: str) -> str | None:
    org, event_id = UUID(organization_id), UUID(anomaly_id)
    with get_worker_db_session(organization_id=org) as db:
        # Serialize ingestion within one tenant so concurrent deliveries cannot open duplicates.
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:scope))"), {"scope": str(org)})
        existing = db.scalar(
            select(IncidentEvent).where(
                IncidentEvent.organization_id == org, IncidentEvent.anomaly_id == event_id
            )
        )
        if existing:
            return str(existing.incident_id)
        anomaly = db.scalar(
            select(AnomalyEvent).where(
                AnomalyEvent.organization_id == org, AnomalyEvent.id == event_id
            )
        )
        if anomaly is None:
            return None
        service = db.scalar(
            select(TelemetryService).where(
                TelemetryService.organization_id == org, TelemetryService.id == anomaly.service_id
            )
        )
        if service is None:
            return None
        candidates = db.scalars(
            select(Incident)
            .where(
                Incident.organization_id == org,
                Incident.service_id == service.id,
                Incident.last_observed_at >= anomaly.window_start - timedelta(minutes=5),
            )
            .order_by(Incident.last_observed_at.desc())
            .limit(10)
        ).all()
        incident = next((row for row in candidates if correlates(row, anomaly)), None)
        observed_severity = severity(service, anomaly)
        if incident is None:
            incident = Incident(
                organization_id=org,
                service_id=service.id,
                title=f"{service.name} anomaly",
                description="Automatically detected operational anomaly",
                severity=observed_severity,
                status="DETECTED",
                fingerprint=fingerprint(org, service.id, anomaly.id),
                first_observed_at=anomaly.window_start,
                last_observed_at=anomaly.last_seen_at,
            )
            db.add(incident)
            db.flush()
            db.add(
                IncidentHistory(
                    organization_id=org,
                    incident_id=incident.id,
                    kind="created",
                    detail={"source_anomaly": str(anomaly.id), "severity": observed_severity},
                )
            )
            if observed_severity == "P1":
                db.add(
                    IncidentNotification(
                        organization_id=org,
                        incident_id=incident.id,
                        kind="critical_created",
                        detail={"severity": observed_severity},
                    )
                )
        else:
            incident.last_observed_at = max(incident.last_observed_at, anomaly.last_seen_at)
            if int(observed_severity[1]) < int(incident.severity[1]):
                incident.severity = observed_severity
                db.add(
                    IncidentHistory(
                        organization_id=org,
                        incident_id=incident.id,
                        kind="severity",
                        detail={"severity": observed_severity},
                    )
                )
            incident.version += 1
        db.add(
            IncidentEvent(
                organization_id=org,
                incident_id=incident.id,
                anomaly_id=anomaly.id,
                observed_at=anomaly.detected_at,
                explanation=(
                    "same service and overlapping five-minute window"
                    if len(candidates)
                    else "first anomaly"
                ),
                evidence={"fingerprint": str(anomaly.fingerprint), "method": anomaly.method},
            )
        )
        return str(incident.id)


@celery_app.task(name="app.workers.tasks_incident.schedule", soft_time_limit=20, time_limit=25)
def schedule() -> int:
    from app.core.config import get_settings

    org = get_settings().TELEMETRY_ORGANIZATION_ID
    if org is None:
        return 0
    with get_worker_db_session(organization_id=org) as db:
        missing = db.scalars(
            select(AnomalyEvent.id)
            .outerjoin(
                IncidentEvent,
                (IncidentEvent.organization_id == AnomalyEvent.organization_id)
                & (IncidentEvent.anomaly_id == AnomalyEvent.id),
            )
            .where(AnomalyEvent.organization_id == org, IncidentEvent.id.is_(None))
            .order_by(AnomalyEvent.detected_at)
            .limit(100)
        ).all()
    for anomaly_id in missing:
        ingest.delay(str(org), str(anomaly_id))
    return len(missing)


@celery_app.task(
    name="app.workers.tasks_incident.deliver_notifications",
    autoretry_for=(RedisError,),
    retry_backoff=True,
    max_retries=3,
    soft_time_limit=20,
    time_limit=25,
)
def deliver_notifications() -> int:
    from app.core.config import get_settings

    settings = get_settings()
    org = settings.TELEMETRY_ORGANIZATION_ID
    if org is None:
        return 0
    with get_worker_db_session(organization_id=org) as db:
        pending = db.scalars(
            select(IncidentNotification)
            .where(
                IncidentNotification.organization_id == org,
                IncidentNotification.delivered_at.is_(None),
            )
            .order_by(IncidentNotification.created_at)
            .limit(100)
            .with_for_update(skip_locked=True)
        ).all()
        with Redis.from_url(
            settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=2
        ) as redis:
            provider = RedisNotificationProvider(redis)
            for item in pending:
                provider.publish(
                    org,
                    {
                        "id": str(item.id),
                        "incident_id": str(item.incident_id),
                        "kind": item.kind,
                        "detail": item.detail,
                    },
                )
                item.delivered_at = datetime.now(UTC)
        return len(pending)
