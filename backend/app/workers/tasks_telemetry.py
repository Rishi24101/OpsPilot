"""Backfill a bounded set of authentic startup events into the tenant registry."""

import asyncio
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.exceptions import ExternalServiceError, NotFoundError
from app.models.telemetry import TelemetryDeployment, TelemetryService
from app.schemas.telemetry import ServiceIdentity, TelemetryLog, TimeWindow
from app.services.telemetry import MAX_LOGS, organization_scope, telemetry_store
from app.workers.celery_app import celery_app
from app.workers.db import get_worker_db_session


async def startup_events(identity: ServiceIdentity) -> list[TelemetryLog]:
    async with telemetry_store() as store:
        return await store.logs(
            identity, TimeWindow.recent(24 * 60), limit=MAX_LOGS, mode="deployments"
        )


@celery_app.task(
    name="app.workers.tasks_telemetry.import_deployments",
    autoretry_for=(ExternalServiceError,),
    retry_backoff=True,
    retry_backoff_max=15,
    max_retries=3,
)
def import_deployments(organization: str, service_id: str) -> dict[str, int]:
    org, identifier = UUID(organization), UUID(service_id)
    organization_scope(org)
    with get_worker_db_session(organization_id=org) as db:
        service = db.scalar(
            select(TelemetryService).where(
                TelemetryService.organization_id == org, TelemetryService.id == identifier
            )
        )
        if service is None:
            raise NotFoundError("Telemetry service was not found.")
        identity = ServiceIdentity.model_validate(service)
    events = asyncio.run(startup_events(identity))
    rows = [
        {
            "organization_id": org,
            "service_id": identifier,
            "event_id": event.event_id,
            "version": event.deployment_version,
            "deployed_at": event.timestamp,
        }
        for event in events
        if event.event_id is not None and event.operation == "deployment_started"
    ]
    if not rows:
        return {"inserted": 0}
    with get_worker_db_session(organization_id=org) as db:
        inserted = db.execute(
            insert(TelemetryDeployment)
            .values(rows)
            .on_conflict_do_nothing()
            .returning(TelemetryDeployment.event_id)
        )
        return {"inserted": len(inserted.all())}
