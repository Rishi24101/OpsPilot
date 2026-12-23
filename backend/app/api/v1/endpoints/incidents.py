"""Tenant scoped service registry and incident collaboration API."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.core.exceptions import NotFoundError
from app.db.session import set_tenant_context
from app.dependencies.auth import DbSession
from app.dependencies.rbac import Permission, has_permission, require_permission
from app.models.incident import (
    Incident,
    IncidentComment,
    IncidentCorrelation,
    IncidentEvent,
    IncidentHistory,
    IncidentNotification,
    ServiceDependency,
)
from app.models.telemetry import TelemetryService
from app.models.user import User
from app.services.incidents import TERMINAL, TRANSITIONS

router = APIRouter(tags=["Incidents"])
Reader = Annotated[User, Depends(require_permission(Permission.INCIDENT_READ))]
Manager = Annotated[User, Depends(require_permission(Permission.INCIDENT_MANAGE))]
ServiceReader = Annotated[User, Depends(require_permission(Permission.SERVICE_READ))]
ServiceManager = Annotated[User, Depends(require_permission(Permission.SERVICE_MANAGE))]


class ServiceInput(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    environment: str = Field(default="development", min_length=1, max_length=32)
    description: str = Field(default="", max_length=2000)
    criticality: str = Field(default="medium", pattern="^(critical|high|medium|low)$")
    owner: str | None = Field(default=None, max_length=120)
    health: str = Field(default="unknown", pattern="^(unknown|healthy|degraded|unhealthy)$")
    deployment_version: str | None = Field(default=None, max_length=64)
    dependencies: list[UUID] = Field(default_factory=list, max_length=32)


class ServicePatch(BaseModel):
    description: str | None = Field(default=None, max_length=2000)
    criticality: str | None = Field(default=None, pattern="^(critical|high|medium|low)$")
    owner: str | None = Field(default=None, max_length=120)
    health: str | None = Field(default=None, pattern="^(unknown|healthy|degraded|unhealthy)$")
    deployment_version: str | None = Field(default=None, max_length=64)
    dependencies: list[UUID] | None = Field(default=None, max_length=32)


class ServiceView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    environment: str
    description: str
    criticality: str
    owner: str | None
    health: str
    deployment_version: str | None
    active: bool
    created_at: datetime


class IncidentInput(BaseModel):
    service_id: UUID
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=5000)
    severity: str = Field(pattern="^P[1-4]$")


class IncidentView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    service_id: UUID
    title: str
    description: str
    severity: str
    status: str
    assigned_user_id: UUID | None
    first_observed_at: datetime
    last_observed_at: datetime
    resolved_at: datetime | None
    resolution_summary: str | None
    version: int


class TransitionInput(BaseModel):
    status: str
    version: int = Field(ge=1)
    summary: str | None = Field(default=None, max_length=5000)


class AssignmentInput(BaseModel):
    user_id: UUID | None
    version: int = Field(ge=1)


class SeverityInput(BaseModel):
    severity: str = Field(pattern="^P[1-4]$")
    version: int = Field(ge=1)


class CommentInput(BaseModel):
    body: str = Field(min_length=1, max_length=5000)
    internal: bool = False


class RelatedInput(BaseModel):
    incident_id: UUID
    explanation: str = Field(min_length=1, max_length=1000)


async def incident_or_404(session: DbSession, org: UUID, incident_id: UUID) -> Incident:
    row = await session.scalar(
        select(Incident)
        .where(Incident.organization_id == org, Incident.id == incident_id)
        .with_for_update()
    )
    if row is None:
        raise NotFoundError("Incident was not found.")
    return row


def audit(
    session: DbSession,
    incident: Incident,
    kind: str,
    user_id: UUID | None,
    detail: dict[str, object],
) -> None:
    session.add(
        IncidentHistory(
            organization_id=incident.organization_id,
            incident_id=incident.id,
            actor_id=user_id,
            kind=kind,
            detail=detail,
        )
    )
    if kind in {"assignment", "escalation", "resolution", "reopening"}:
        session.add(
            IncidentNotification(
                organization_id=incident.organization_id,
                incident_id=incident.id,
                kind=kind,
                detail=detail,
            )
        )


@router.get("/services", response_model=list[ServiceView])
async def services(
    user: ServiceReader,
    session: DbSession,
    active: bool = True,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> list[ServiceView]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        rows = await session.scalars(
            select(TelemetryService)
            .where(
                TelemetryService.organization_id == user.organization_id,
                TelemetryService.active == active,
            )
            .order_by(TelemetryService.name)
            .offset(offset)
            .limit(limit)
        )
        return [ServiceView.model_validate(row) for row in rows]


@router.post("/services", response_model=ServiceView, status_code=201)
async def create_service(
    payload: ServiceInput, user: ServiceManager, session: DbSession
) -> ServiceView:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        row = TelemetryService(
            organization_id=user.organization_id, **payload.model_dump(exclude={"dependencies"})
        )
        session.add(row)
        await session.flush()
        await update_dependencies(session, row, payload.dependencies)
        await session.flush()
        return ServiceView.model_validate(row)


async def update_dependencies(
    session: DbSession, service: TelemetryService, ids: list[UUID]
) -> None:
    if service.id in ids or len(ids) != len(set(ids)):
        raise HTTPException(422, "Dependencies must be distinct other services.")
    if ids:
        found = (
            await session.scalars(
                select(TelemetryService.id).where(
                    TelemetryService.organization_id == service.organization_id,
                    TelemetryService.id.in_(ids),
                    TelemetryService.active.is_(True),
                )
            )
        ).all()
        if len(found) != len(ids):
            raise HTTPException(422, "A dependency was not found in this organization.")
    existing = (
        await session.scalars(
            select(ServiceDependency).where(
                ServiceDependency.organization_id == service.organization_id,
                ServiceDependency.service_id == service.id,
            )
        )
    ).all()
    for edge in existing:
        await session.delete(edge)
    await session.flush()
    for dependency in ids:
        session.add(
            ServiceDependency(
                organization_id=service.organization_id,
                service_id=service.id,
                depends_on_id=dependency,
            )
        )


@router.patch("/services/{service_id}", response_model=ServiceView)
async def patch_service(
    service_id: UUID, payload: ServicePatch, user: ServiceManager, session: DbSession
) -> ServiceView:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        row = await session.scalar(
            select(TelemetryService)
            .where(
                TelemetryService.organization_id == user.organization_id,
                TelemetryService.id == service_id,
                TelemetryService.active.is_(True),
            )
            .with_for_update()
        )
        if row is None:
            raise NotFoundError("Service was not found.")
        for name, value in payload.model_dump(exclude_unset=True, exclude={"dependencies"}).items():
            if name in {"description", "criticality", "health"} and value is None:
                raise HTTPException(422, f"{name} cannot be null.")
            setattr(row, name, value)
        if payload.dependencies is not None:
            await update_dependencies(session, row, payload.dependencies)
        return ServiceView.model_validate(row)


@router.delete("/services/{service_id}", status_code=204)
async def deactivate_service(service_id: UUID, user: ServiceManager, session: DbSession) -> None:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        row = await session.scalar(
            select(TelemetryService)
            .where(
                TelemetryService.organization_id == user.organization_id,
                TelemetryService.id == service_id,
            )
            .with_for_update()
        )
        if row is None:
            raise NotFoundError("Service was not found.")
        row.active = False


@router.get("/services/{service_id}/dependencies")
async def service_dependencies(
    service_id: UUID, user: ServiceReader, session: DbSession
) -> list[UUID]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        service = await session.scalar(
            select(TelemetryService.id).where(
                TelemetryService.organization_id == user.organization_id,
                TelemetryService.id == service_id,
            )
        )
        if service is None:
            raise NotFoundError("Service was not found.")
        rows = await session.scalars(
            select(ServiceDependency.depends_on_id).where(
                ServiceDependency.organization_id == user.organization_id,
                ServiceDependency.service_id == service_id,
            )
        )
        return list(rows)


@router.get("/incidents", response_model=list[IncidentView])
async def incidents(
    user: Reader,
    session: DbSession,
    status: str | None = None,
    severity: str | None = None,
    search: str | None = Query(default=None, max_length=100),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> list[IncidentView]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        query = select(Incident).where(Incident.organization_id == user.organization_id)
        if status:
            query = query.where(Incident.status == status)
        if severity:
            query = query.where(Incident.severity == severity)
        if search:
            query = query.where(Incident.title.ilike(f"%{search}%"))
        rows = await session.scalars(
            query.order_by(Incident.created_at.desc()).offset(offset).limit(limit)
        )
        return [IncidentView.model_validate(row) for row in rows]


@router.post("/incidents", response_model=IncidentView, status_code=201)
async def create_incident(
    payload: IncidentInput, user: Manager, session: DbSession
) -> IncidentView:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        service = await session.scalar(
            select(TelemetryService).where(
                TelemetryService.organization_id == user.organization_id,
                TelemetryService.id == payload.service_id,
                TelemetryService.active.is_(True),
            )
        )
        if service is None:
            raise NotFoundError("Service was not found.")
        now = datetime.now(UTC)
        row = Incident(
            organization_id=user.organization_id,
            fingerprint=uuid4(),
            first_observed_at=now,
            last_observed_at=now,
            **payload.model_dump(),
        )
        session.add(row)
        await session.flush()
        audit(session, row, "created", user.id, {"source": "manual"})
        return IncidentView.model_validate(row)


@router.get("/incidents/dashboard")
async def dashboard(user: Reader, session: DbSession) -> dict[str, int]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        rows = await session.execute(
            select(Incident.severity, func.count())
            .where(
                Incident.organization_id == user.organization_id, Incident.status.not_in(TERMINAL)
            )
            .group_by(Incident.severity)
        )
        return {severity: count for severity, count in rows}


@router.get("/incidents/{incident_id}", response_model=IncidentView)
async def get_incident(incident_id: UUID, user: Reader, session: DbSession) -> IncidentView:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        return IncidentView.model_validate(
            await incident_or_404(session, user.organization_id, incident_id)
        )


@router.post("/incidents/{incident_id}/transitions", response_model=IncidentView)
async def transition(
    incident_id: UUID, payload: TransitionInput, user: Manager, session: DbSession
) -> IncidentView:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        row = await incident_or_404(session, user.organization_id, incident_id)
        if row.version != payload.version:
            raise HTTPException(409, "Incident changed. Refresh and retry.")
        if payload.status not in TRANSITIONS.get(row.status, frozenset()):
            raise HTTPException(400, "Invalid incident transition.")
        if payload.status == "RESOLVED" and not payload.summary:
            raise HTTPException(422, "Resolution requires a summary.")
        before = row.status
        row.status = payload.status
        row.version += 1
        if payload.status in TERMINAL:
            row.resolved_at = datetime.now(UTC)
            row.resolution_summary = payload.summary
        elif before in TERMINAL:
            row.resolved_at = None
        kind = {"ESCALATED": "escalation", "RESOLVED": "resolution"}.get(
            payload.status, "reopening" if before in TERMINAL else "status"
        )
        audit(
            session,
            row,
            kind,
            user.id,
            {"from": before, "to": row.status, "summary": payload.summary},
        )
        return IncidentView.model_validate(row)


@router.post("/incidents/{incident_id}/assignment", response_model=IncidentView)
async def assign(
    incident_id: UUID, payload: AssignmentInput, user: Manager, session: DbSession
) -> IncidentView:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        row = await incident_or_404(session, user.organization_id, incident_id)
        if row.version != payload.version:
            raise HTTPException(409, "Incident changed. Refresh and retry.")
        if payload.user_id is not None:
            target = await session.scalar(
                select(User.id).where(
                    User.organization_id == user.organization_id,
                    User.id == payload.user_id,
                    User.is_active.is_(True),
                )
            )
            if target is None:
                raise NotFoundError("Assignee was not found.")
        row.assigned_user_id = payload.user_id
        row.version += 1
        audit(
            session,
            row,
            "assignment",
            user.id,
            {"user_id": str(payload.user_id) if payload.user_id else None},
        )
        return IncidentView.model_validate(row)


@router.post("/incidents/{incident_id}/severity", response_model=IncidentView)
async def set_severity(
    incident_id: UUID, payload: SeverityInput, user: Manager, session: DbSession
) -> IncidentView:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        row = await incident_or_404(session, user.organization_id, incident_id)
        if row.version != payload.version:
            raise HTTPException(409, "Incident changed. Refresh and retry.")
        before = row.severity
        row.severity = payload.severity
        row.version += 1
        audit(session, row, "severity", user.id, {"from": before, "to": row.severity})
        return IncidentView.model_validate(row)


@router.post("/incidents/{incident_id}/comments", status_code=201)
async def comment(
    incident_id: UUID, payload: CommentInput, user: Manager, session: DbSession
) -> dict[str, str]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        row = await incident_or_404(session, user.organization_id, incident_id)
        item = IncidentComment(
            organization_id=user.organization_id,
            incident_id=row.id,
            author_id=user.id,
            **payload.model_dump(),
        )
        session.add(item)
        await session.flush()
        return {"id": str(item.id)}


@router.get("/incidents/{incident_id}/comments")
async def comments(incident_id: UUID, user: Reader, session: DbSession) -> list[dict[str, object]]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        await incident_or_404(session, user.organization_id, incident_id)
        query = select(IncidentComment).where(
            IncidentComment.organization_id == user.organization_id,
            IncidentComment.incident_id == incident_id,
        )
        if not has_permission(user.role, Permission.INCIDENT_MANAGE):
            query = query.where(IncidentComment.internal.is_(False))
        rows = await session.scalars(query.order_by(IncidentComment.created_at).limit(500))
        return [
            {
                "id": str(row.id),
                "author_id": str(row.author_id),
                "body": row.body,
                "internal": row.internal,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]


@router.get("/incidents/{incident_id}/history")
async def history(incident_id: UUID, user: Reader, session: DbSession) -> list[dict[str, object]]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        await incident_or_404(session, user.organization_id, incident_id)
        rows = await session.scalars(
            select(IncidentHistory)
            .where(
                IncidentHistory.organization_id == user.organization_id,
                IncidentHistory.incident_id == incident_id,
            )
            .order_by(IncidentHistory.created_at)
            .limit(500)
        )
        return [
            {"kind": row.kind, "detail": row.detail, "at": row.created_at.isoformat()}
            for row in rows
        ]


@router.get("/incidents/{incident_id}/related")
async def related(incident_id: UUID, user: Reader, session: DbSession) -> list[dict[str, str]]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        await incident_or_404(session, user.organization_id, incident_id)
        rows = await session.scalars(
            select(IncidentCorrelation).where(
                IncidentCorrelation.organization_id == user.organization_id,
                IncidentCorrelation.incident_id == incident_id,
            )
        )
        return [
            {"incident_id": str(row.related_id), "explanation": row.explanation} for row in rows
        ]


@router.post("/incidents/{incident_id}/related", status_code=201)
async def link_related(
    incident_id: UUID, payload: RelatedInput, user: Manager, session: DbSession
) -> dict[str, str]:
    if incident_id == payload.incident_id:
        raise HTTPException(422, "An incident cannot be related to itself.")
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        first = await incident_or_404(session, user.organization_id, incident_id)
        await incident_or_404(session, user.organization_id, payload.incident_id)
        existing = await session.scalar(
            select(IncidentCorrelation).where(
                IncidentCorrelation.organization_id == user.organization_id,
                IncidentCorrelation.incident_id == incident_id,
                IncidentCorrelation.related_id == payload.incident_id,
            )
        )
        if existing:
            raise HTTPException(409, "These incidents are already linked.")
        session.add(
            IncidentCorrelation(
                organization_id=user.organization_id,
                incident_id=incident_id,
                related_id=payload.incident_id,
                explanation=payload.explanation,
            )
        )
        audit(session, first, "correlation", user.id, payload.model_dump(mode="json"))
        return {"incident_id": str(payload.incident_id)}


@router.get("/incidents/{incident_id}/events")
async def events(incident_id: UUID, user: Reader, session: DbSession) -> list[dict[str, object]]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        await incident_or_404(session, user.organization_id, incident_id)
        rows = await session.scalars(
            select(IncidentEvent)
            .where(
                IncidentEvent.organization_id == user.organization_id,
                IncidentEvent.incident_id == incident_id,
            )
            .order_by(IncidentEvent.observed_at)
            .limit(500)
        )
        return [
            {
                "anomaly_id": str(row.anomaly_id),
                "explanation": row.explanation,
                "observed_at": row.observed_at.isoformat(),
            }
            for row in rows
        ]
