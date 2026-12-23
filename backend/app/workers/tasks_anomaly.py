"""Bounded anomaly scheduling, training and idempotent episode persistence."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import structlog
from celery import Task
from kombu.exceptions import OperationalError
from redis import Redis
from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError as DatabaseOperationalError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import ExternalServiceError
from app.models.anomaly import AnomalyEvent, AnomalyModel, AnomalyMonitor
from app.models.telemetry import TelemetryService
from app.schemas.anomaly import DetectionConfig, FeatureWindow, Minutes, TrainingRequest
from app.schemas.telemetry import ServiceIdentity, TimeWindow
from app.services.anomaly_detection import assess, baselines
from app.services.anomaly_features import align, load_features
from app.services.anomaly_lifecycle import Progress, step
from app.services.telemetry import organization_scope, telemetry_store
from app.workers.celery_app import celery_app
from app.workers.db import get_worker_db_session

logger = structlog.get_logger(__name__)
TRANSIENT = (ExternalServiceError, DatabaseOperationalError, RedisError, OperationalError)
INTERVALS: dict[int, Minutes] = {1: 1, 5: 5, 15: 15}


def service_identity(db: Session, organization: UUID, service_id: UUID) -> ServiceIdentity:
    service = db.scalar(
        select(TelemetryService).where(
            TelemetryService.id == service_id,
            TelemetryService.organization_id == organization,
        )
    )
    if service is None:
        raise ValueError("Unknown service.")
    return ServiceIdentity.model_validate(service)


async def collect(
    identity: ServiceIdentity, window: TimeWindow, minutes: Minutes
) -> list[FeatureWindow]:
    async with telemetry_store() as store:
        return await load_features(store, identity, window, minutes)


@celery_app.task(
    name="app.workers.tasks_anomaly.schedule_detection",
    autoretry_for=TRANSIENT,
    retry_backoff=True,
    max_retries=2,
    soft_time_limit=15,
    time_limit=20,
)
def schedule_detection() -> dict[str, int]:
    settings = get_settings()
    org = settings.TELEMETRY_ORGANIZATION_ID
    if org is None:
        return {"queued": 0}
    now = datetime.now(UTC)
    with get_worker_db_session(organization_id=org) as db:
        db.execute(
            update(AnomalyModel)
            .where(
                AnomalyModel.organization_id == org,
                AnomalyModel.status.in_(("queued", "running")),
                AnomalyModel.created_at < now - timedelta(minutes=30),
            )
            .values(status="failed", error="training_expired", finished_at=now)
        )
        monitors = db.scalars(
            select(AnomalyMonitor).where(AnomalyMonitor.organization_id == org)
        ).all()
    queued = 0
    with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=2) as redis:
        for monitor in monitors:
            if not DetectionConfig.model_validate(monitor.config).enabled:
                continue
            minutes = INTERVALS[monitor.minutes]
            end = align(now - timedelta(seconds=12), minutes)
            if monitor.last_end is not None and end <= monitor.last_end:
                continue
            key = f"opspilot:anomaly:dispatch:{org}:{monitor.service_id}:{minutes}:{int(end.timestamp())}"
            if not redis.set(key, "queued", nx=True, ex=50):
                continue
            try:
                detect_window.apply_async(
                    args=(str(org), str(monitor.service_id), minutes, end.isoformat()), retry=False
                )
            except OperationalError:
                redis.delete(key)
                raise
            queued += 1
    return {"queued": queued}


def record_transition(event: AnomalyEvent, transition: str, end: datetime) -> None:
    if transition != "continuing":
        history = event.evidence.get("transitions", [])
        event.evidence = {
            **event.evidence,
            "transitions": [
                *history[-19:],
                {"type": transition, "at": end.isoformat(), "severity": event.severity},
            ],
        }


def apply_windows(
    db: Session,
    monitor: AnomalyMonitor,
    model: AnomalyModel | None,
    rows: list[FeatureWindow],
    end: datetime,
) -> int:
    config = DetectionConfig.model_validate(monitor.config)
    if not config.enabled:
        return 0
    minutes = INTERVALS[monitor.minutes]
    interval = timedelta(minutes=minutes)
    forest = None
    if model and model.artifact:
        from app.services.anomaly_model import Forest

        forest = Forest.model_validate(model.artifact)
    active = db.scalar(
        select(AnomalyEvent).where(
            AnomalyEvent.organization_id == monitor.organization_id,
            AnomalyEvent.service_id == monitor.service_id,
            AnomalyEvent.minutes == minutes,
            AnomalyEvent.recovered_at.is_(None),
        )
    )
    seen = (
        active is not None
        or db.scalar(
            select(AnomalyEvent.id)
            .where(
                AnomalyEvent.organization_id == monitor.organization_id,
                AnomalyEvent.service_id == monitor.service_id,
                AnomalyEvent.minutes == minutes,
            )
            .limit(1)
        )
        is not None
    )
    progress = Progress(monitor.anomaly_streak, monitor.clear_streak, monitor.cooldown_until)
    last = monitor.last_end
    changes = 0
    for row in rows:
        if (
            (last is None and row.end != end)
            or (last is not None and row.end <= last)
            or row.end < end - 2 * interval
        ):
            continue
        if last is not None and row.end - last != interval:
            progress = Progress(cooldown_until=progress.cooldown_until)
        prior = baselines(rows, row, minutes, config.minimum_baseline)
        score = forest.score(row) if forest else None
        threshold = config.ml_threshold or (model.threshold if model else None)
        decision = assess(row, prior, config, score, threshold)
        progress, transition = step(
            progress,
            decision,
            config,
            minutes,
            row.end,
            active=active is not None,
            seen=seen,
            severity_changed=active is not None and active.severity != decision.severity,
        )
        last = row.end
        if transition == "recovered" and active is not None:
            active.recovered_at = row.end
            active.transition = transition
            record_transition(active, transition, row.end)
            active = None
            db.flush()
            changes += 1
        elif transition:
            snapshot = {
                **row.model_dump(mode="json"),
                "baseline": {
                    key: {
                        **asdict(base),
                        "change": (
                            (value - base.mean)
                            if (value := row.values.get(key)) is not None
                            else None
                        ),
                    }
                    for key, base in prior.items()
                },
                "ml_flag": decision.ml_flag,
            }
            if active is None:
                fingerprint = uuid5(
                    NAMESPACE_URL,
                    f"opspilot/{monitor.organization_id}/{monitor.service_id}/{minutes}/{row.end.isoformat()}",
                )
                active = AnomalyEvent(
                    organization_id=monitor.organization_id,
                    service_id=monitor.service_id,
                    minutes=minutes,
                    fingerprint=fingerprint,
                    detected_at=datetime.now(UTC),
                    window_start=row.end - interval,
                    window_end=row.end,
                    occurrences=0,
                )
                db.add(active)
                seen = True
            active.last_seen_at = row.end
            active.window_start, active.window_end = row.end - interval, row.end
            active.occurrences += 1
            active.transition = transition
            active.severity = decision.severity
            active.method = decision.method
            active.snapshot = snapshot
            active.violations = [
                *(f"rule:{key}" for key in decision.rules),
                *(f"statistical:{key}" for key in decision.statistics),
            ]
            active.score = score
            active.model_version = model.id if model and score is not None else None
            active.evidence = {
                **(active.evidence or {}),
                "service_id": str(monitor.service_id),
                "source": "prometheus",
                "start": (row.end - interval).isoformat(),
                "end": row.end.isoformat(),
            }
            record_transition(active, transition, row.end)
            changes += 1
    monitor.last_end = last
    monitor.anomaly_streak = progress.anomaly_streak
    monitor.clear_streak = progress.clear_streak
    monitor.cooldown_until = progress.cooldown_until
    return changes


@celery_app.task(
    name="app.workers.tasks_anomaly.detect_window",
    autoretry_for=TRANSIENT,
    retry_backoff=True,
    max_retries=2,
    soft_time_limit=35,
    time_limit=45,
)
def detect_window(
    organization: str, service_id: str, interval: int, closing: str
) -> dict[str, int]:
    org, identifier, minutes = UUID(organization), UUID(service_id), INTERVALS[interval]
    end = datetime.fromisoformat(closing)
    organization_scope(org)
    latest = align(datetime.now(UTC) - timedelta(seconds=12), minutes)
    if (
        end.utcoffset() is None
        or align(end, minutes) != end
        or not latest - timedelta(minutes=2 * minutes) <= end <= latest
    ):
        return {"transitions": 0}
    with get_worker_db_session(organization_id=org) as db:
        identity = service_identity(db, org, identifier)
    rows = asyncio.run(
        collect(identity, TimeWindow(start=end - timedelta(minutes=16 * minutes), end=end), minutes)
    )
    with get_worker_db_session(organization_id=org) as db:
        monitor = db.scalar(
            select(AnomalyMonitor)
            .where(
                AnomalyMonitor.organization_id == org,
                AnomalyMonitor.service_id == identifier,
                AnomalyMonitor.minutes == minutes,
            )
            .with_for_update()
        )
        if monitor is None or (monitor.last_end is not None and monitor.last_end >= end):
            return {"transitions": 0}
        model = db.scalar(
            select(AnomalyModel)
            .where(
                AnomalyModel.organization_id == org,
                AnomalyModel.service_id == identifier,
                AnomalyModel.minutes == minutes,
                AnomalyModel.status == "succeeded",
            )
            .order_by(AnomalyModel.finished_at.desc())
            .limit(1)
        )
        return {"transitions": apply_windows(db, monitor, model, rows, end)}


def finish(org: UUID, identifier: UUID, **values: Any) -> None:
    with get_worker_db_session(organization_id=org) as db:
        db.execute(
            update(AnomalyModel)
            .where(
                AnomalyModel.organization_id == org,
                AnomalyModel.id == identifier,
                AnomalyModel.status == "running",
            )
            .values(**values)
        )


@celery_app.task(
    bind=True,
    name="app.workers.tasks_anomaly.train_model",
    autoretry_for=TRANSIENT,
    retry_backoff=True,
    max_retries=2,
    soft_time_limit=105,
    time_limit=120,
)
def train_model(
    self: Task[..., dict[str, str]], organization: str, model_id: str
) -> dict[str, str]:
    org, identifier = UUID(organization), UUID(model_id)
    organization_scope(org)
    with get_worker_db_session(organization_id=org) as db:
        job = db.scalar(
            select(AnomalyModel)
            .where(
                AnomalyModel.organization_id == org,
                AnomalyModel.id == identifier,
            )
            .with_for_update()
        )
        if job is None or job.status != "queued":
            return {"status": "ignored"}
        job.status, job.started_at = "running", datetime.now(UTC)
        identity = service_identity(db, org, job.service_id)
        minutes = INTERVALS[job.minutes]
        request = TrainingRequest.model_validate(job.requested)
        monitor = db.get(AnomalyMonitor, (org, identity.id, minutes))
        config = DetectionConfig.model_validate(monitor.config) if monitor else DetectionConfig()
    try:
        from app.services.anomaly_evaluation import evaluate_model

        series = asyncio.run(
            collect(identity, TimeWindow(start=request.start, end=request.end), minutes)
        )
        forest, threshold, evaluation = evaluate_model(
            series, request, identity.name, minutes, config
        )
    except Exception as exc:
        if isinstance(exc, TRANSIENT) and self.request.retries < 2:
            finish(org, identifier, status="queued", started_at=None)
            raise
        code = "insufficient_or_invalid_data" if isinstance(exc, ValueError) else "training_failed"
        finish(org, identifier, status="failed", finished_at=datetime.now(UTC), error=code)
        logger.error("Anomaly training failed", model_id=str(identifier), error=type(exc).__name__)
        return {"status": "failed"}
    finish(
        org,
        identifier,
        status="succeeded",
        finished_at=datetime.now(UTC),
        artifact=forest.model_dump(mode="json"),
        threshold=threshold,
        evaluation=evaluation,
    )
    return {"status": "succeeded"}
