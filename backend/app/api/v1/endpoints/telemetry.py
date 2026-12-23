"""Authorized telemetry queries for the local observability lab."""

from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from kombu.exceptions import OperationalError
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from starlette.concurrency import run_in_threadpool

from app.core.exceptions import ExternalServiceError, NotFoundError
from app.db.session import set_tenant_context
from app.dependencies.auth import DbSession
from app.dependencies.rbac import Permission, require_permission
from app.models.telemetry import TelemetryDeployment, TelemetryService
from app.models.user import User
from app.schemas.telemetry import (
    DeploymentEvent,
    ErrorSummary,
    MetricName,
    MetricResult,
    ServiceHealth,
    ServiceIdentity,
    ServiceName,
    TelemetryLog,
    TimeWindow,
    TraceID,
    TraceResult,
)
from app.services.telemetry import TelemetryStore, organization_scope, telemetry_store

router = APIRouter(prefix="/telemetry", tags=["Telemetry"])
Reader = Annotated[User, Depends(require_permission(Permission.SERVICE_READ))]
Manager = Annotated[User, Depends(require_permission(Permission.SERVICE_MANAGE))]


async def get_store() -> AsyncIterator[TelemetryStore]:
    async with telemetry_store() as store:
        yield store


def time_window(start: datetime | None = None, end: datetime | None = None) -> TimeWindow:
    end = end or TimeWindow.recent(60).end
    try:
        return TimeWindow(start=start or end - timedelta(hours=1), end=end)
    except ValidationError as exc:
        raise HTTPException(
            422, "Use timezone-aware dates and a time window of at most 24 hours."
        ) from exc


async def get_service(service_id: UUID, user: Reader, session: DbSession) -> ServiceIdentity:
    org = user.organization_id
    organization_scope(org)
    async with session.begin():
        await set_tenant_context(session, org)
        service = await session.scalar(
            select(TelemetryService).where(
                TelemetryService.id == service_id, TelemetryService.organization_id == org
            )
        )
        if service is None:
            raise NotFoundError("Telemetry service was not found.")
        return ServiceIdentity.model_validate(service)


Store = Annotated[TelemetryStore, Depends(get_store)]
Window = Annotated[TimeWindow, Depends(time_window)]
Identity = Annotated[ServiceIdentity, Depends(get_service)]


@router.put("/services/by-name/{name}", response_model=ServiceIdentity)
async def enroll(name: ServiceName, user: Manager, session: DbSession) -> ServiceIdentity:
    org = user.organization_id
    organization_scope(org)
    async with session.begin():
        await set_tenant_context(session, org)
        await session.execute(
            insert(TelemetryService)
            .values(organization_id=org, name=name, environment="development")
            .on_conflict_do_nothing(constraint="uq_telemetry_services_identity")
        )
        service = (
            await session.scalars(
                select(TelemetryService).where(
                    TelemetryService.organization_id == org,
                    TelemetryService.name == name,
                    TelemetryService.environment == "development",
                )
            )
        ).one()
        return ServiceIdentity.model_validate(service)


@router.get("/services", response_model=list[ServiceIdentity])
async def list_services(user: Reader, session: DbSession) -> list[ServiceIdentity]:
    org = user.organization_id
    organization_scope(org)
    async with session.begin():
        await set_tenant_context(session, org)
        services = await session.scalars(
            select(TelemetryService)
            .where(TelemetryService.organization_id == org)
            .order_by(TelemetryService.name)
        )
        return [ServiceIdentity.model_validate(service) for service in services]


@router.get("/services/{service_id}/logs")
async def logs(
    service: Identity,
    store: Store,
    window: Window,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    trace_id: TraceID | None = None,
) -> list[TelemetryLog]:
    return await store.logs(service, window, limit=limit, trace_id=trace_id)


@router.get("/services/{service_id}/metrics")
async def metrics(
    service: Identity, store: Store, window: Window, metric: MetricName
) -> MetricResult:
    return await store.metrics(service, metric, window)


@router.get("/services/{service_id}/traces/{trace_id}")
async def trace(service: Identity, store: Store, window: Window, trace_id: TraceID) -> TraceResult:
    return await store.trace(service, trace_id, window)


@router.get("/services/{service_id}/errors")
async def errors(service: Identity, store: Store, window: Window) -> ErrorSummary:
    return await store.errors(service, window)


@router.get("/services/{service_id}/health")
async def health(service: Identity, store: Store) -> ServiceHealth:
    return await store.health(service)


@router.get("/services/{service_id}/deployments")
async def deployments(
    service: Identity, session: DbSession, window: Window
) -> list[DeploymentEvent]:
    async with session.begin():
        await set_tenant_context(session, service.organization_id)
        events = await session.scalars(
            select(TelemetryDeployment)
            .where(
                TelemetryDeployment.organization_id == service.organization_id,
                TelemetryDeployment.service_id == service.id,
                TelemetryDeployment.deployed_at.between(window.start, window.end),
            )
            .order_by(TelemetryDeployment.deployed_at.desc())
            .limit(200)
        )
        return [DeploymentEvent.model_validate(event) for event in events]


@router.post("/services/{service_id}/deployments/sync", status_code=202)
async def synchronize_deployments(service: Identity, _manager: Manager) -> dict[str, str]:
    from app.workers.tasks_telemetry import import_deployments

    try:
        queued = await run_in_threadpool(
            import_deployments.apply_async,
            args=(str(service.organization_id), str(service.id)),
            retry=False,
        )
    except OperationalError as exc:
        raise ExternalServiceError("Could not queue the telemetry metadata import.") from exc
    return {"task_id": str(queued.id)}
