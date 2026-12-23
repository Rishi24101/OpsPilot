"""Tenant-scoped anomaly queries and asynchronous training controls."""

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from kombu.exceptions import OperationalError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.api.v1.endpoints.telemetry import Identity, Manager
from app.core.exceptions import ConflictError, ExternalServiceError, NotFoundError
from app.db.session import set_tenant_context
from app.dependencies.auth import DbSession
from app.models.anomaly import AnomalyEvent, AnomalyModel, AnomalyMonitor
from app.schemas.anomaly import AnomalyView, DetectionConfig, Minutes, ModelView, TrainingRequest

router = APIRouter(prefix="/anomalies/services/{service_id}", tags=["Anomaly detection"])


def resolution(minutes: int = 1) -> Minutes:
    match minutes:
        case 1:
            return 1
        case 5:
            return 5
        case 15:
            return 15
    raise HTTPException(422, "Window must be 1, 5, or 15 minutes.")


Resolution = Annotated[Minutes, Depends(resolution)]
Limit = Annotated[int, Query(ge=1, le=200)]


@router.get("/events")
async def events(
    service: Identity,
    session: DbSession,
    minutes: Resolution,
    limit: Limit = 50,
    state: Literal["all", "active", "recovered"] = "all",
) -> list[AnomalyView]:
    async with session.begin():
        await set_tenant_context(session, service.organization_id)
        statement = select(AnomalyEvent).where(
            AnomalyEvent.organization_id == service.organization_id,
            AnomalyEvent.service_id == service.id,
            AnomalyEvent.minutes == minutes,
        )
        if state == "active":
            statement = statement.where(AnomalyEvent.recovered_at.is_(None))
        if state == "recovered":
            statement = statement.where(AnomalyEvent.recovered_at.is_not(None))
        rows = await session.scalars(
            statement.order_by(AnomalyEvent.detected_at.desc()).limit(limit)
        )
        return [AnomalyView.model_validate(row) for row in rows]


@router.get("/events/{event_id}")
async def event(event_id: UUID, service: Identity, session: DbSession) -> AnomalyView:
    async with session.begin():
        await set_tenant_context(session, service.organization_id)
        row = await session.scalar(
            select(AnomalyEvent).where(
                AnomalyEvent.organization_id == service.organization_id,
                AnomalyEvent.service_id == service.id,
                AnomalyEvent.id == event_id,
            )
        )
        if row is None:
            raise NotFoundError("Anomaly event was not found.")
        return AnomalyView.model_validate(row)


@router.get("/configuration")
async def configuration(
    service: Identity, session: DbSession, minutes: Resolution
) -> DetectionConfig:
    async with session.begin():
        await set_tenant_context(session, service.organization_id)
        row = await session.get(AnomalyMonitor, (service.organization_id, service.id, minutes))
        return DetectionConfig.model_validate(row.config) if row else DetectionConfig()


@router.put("/configuration")
async def set_configuration(
    payload: DetectionConfig,
    service: Identity,
    _manager: Manager,
    session: DbSession,
    minutes: Resolution,
) -> DetectionConfig:
    config = payload.model_dump(mode="json")
    async with session.begin():
        await set_tenant_context(session, service.organization_id)
        await session.execute(
            insert(AnomalyMonitor)
            .values(
                organization_id=service.organization_id,
                service_id=service.id,
                minutes=minutes,
                config=config,
            )
            .on_conflict_do_update(
                index_elements=[
                    AnomalyMonitor.organization_id,
                    AnomalyMonitor.service_id,
                    AnomalyMonitor.minutes,
                ],
                set_={"config": config},
            )
        )
    return payload


@router.post("/models", status_code=202)
async def queue_training(
    payload: TrainingRequest,
    service: Identity,
    _manager: Manager,
    session: DbSession,
    minutes: Resolution,
) -> ModelView:
    from app.workers.celery_app import celery_app

    if payload.end > datetime.now(UTC):
        raise HTTPException(422, "Training requires a completed time range.")
    if any(
        int(boundary.timestamp()) % (minutes * 60) or boundary.microsecond
        for boundary in (payload.start, payload.training_end, payload.validation_end, payload.end)
    ):
        raise HTTPException(422, "Split boundaries must align with the selected UTC window.")
    if any(label.service != service.name for label in payload.scenarios):
        raise HTTPException(422, "Training labels must belong to this service.")
    try:
        async with session.begin():
            await set_tenant_context(session, service.organization_id)
            job = AnomalyModel(
                organization_id=service.organization_id,
                service_id=service.id,
                minutes=minutes,
                status="queued",
                requested=payload.model_dump(mode="json"),
            )
            session.add(job)
            await session.flush()
            queued = ModelView.model_validate(job)
    except IntegrityError as exc:
        raise ConflictError(
            "There is already a pending training job for this service and window."
        ) from exc
    try:
        await run_in_threadpool(
            celery_app.send_task,
            "app.workers.tasks_anomaly.train_model",
            args=(str(service.organization_id), str(queued.id)),
            retry=False,
        )
    except OperationalError as exc:
        async with session.begin():
            await set_tenant_context(session, service.organization_id)
            await session.execute(
                update(AnomalyModel)
                .where(
                    AnomalyModel.organization_id == service.organization_id,
                    AnomalyModel.id == queued.id,
                    AnomalyModel.status == "queued",
                )
                .values(status="failed", error="queue_unavailable", finished_at=datetime.now(UTC))
            )
        raise ExternalServiceError("Unable to queue anomaly training.") from exc
    return queued


@router.get("/models")
async def models(
    service: Identity, session: DbSession, minutes: Resolution, limit: Limit = 50
) -> list[ModelView]:
    async with session.begin():
        await set_tenant_context(session, service.organization_id)
        rows = await session.scalars(
            select(AnomalyModel)
            .where(
                AnomalyModel.organization_id == service.organization_id,
                AnomalyModel.service_id == service.id,
                AnomalyModel.minutes == minutes,
            )
            .order_by(AnomalyModel.created_at.desc())
            .limit(limit)
        )
        return [ModelView.model_validate(row) for row in rows]


async def get_model(model_id: UUID, service: Identity, session: DbSession) -> AnomalyModel:
    async with session.begin():
        await set_tenant_context(session, service.organization_id)
        row = await session.scalar(
            select(AnomalyModel).where(
                AnomalyModel.organization_id == service.organization_id,
                AnomalyModel.service_id == service.id,
                AnomalyModel.id == model_id,
            )
        )
        if row is None:
            raise NotFoundError("Anomaly model was not found.")
        return row


@router.get("/models/{model_id}")
async def model(model_id: UUID, service: Identity, session: DbSession) -> ModelView:
    return ModelView.model_validate(await get_model(model_id, service, session))


@router.get("/models/{model_id}/evaluation")
async def evaluation(model_id: UUID, service: Identity, session: DbSession) -> dict[str, Any]:
    row = await get_model(model_id, service, session)
    if row.evaluation is None:
        raise NotFoundError("This model has no evaluation result.")
    return row.evaluation
