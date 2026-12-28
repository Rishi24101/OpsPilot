"""Evidence-based RCA and human-gated, tenant-scoped remediation API."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.config import get_settings
from app.core.exceptions import ConflictError, ExternalServiceError, NotFoundError, ValidationError
from app.db.session import set_tenant_context
from app.dependencies.auth import DbSession
from app.dependencies.knowledge import get_knowledge_service
from app.dependencies.rbac import Permission, require_permission
from app.models.incident import Incident, ServiceDependency
from app.models.investigation import InvestigationRun
from app.models.telemetry import TelemetryService
from app.models.user import User
from app.repositories.remediation import PostgresPlanRepository
from app.services.investigations import Evidence, RCAReport
from app.services.knowledge_base import KnowledgeService
from app.services.model_provider import redact
from app.services.rca_engine import RCAAnalysis, rank_investigation, redact_nested
from app.services.remediation import (
    RemediationCoordinator,
    RemediationPlan,
    SimulatedActionProvider,
    UnconfiguredProductionProvider,
)

router = APIRouter(prefix="/incidents/{incident_id}", tags=["Root Cause and Remediation"])
Reader = Annotated[User, Depends(require_permission(Permission.INVESTIGATION_READ))]
Proposer = Annotated[User, Depends(require_permission(Permission.INVESTIGATION_RUN))]
Approver = Annotated[User, Depends(require_permission(Permission.REMEDIATION_APPROVE))]
Executor = Annotated[User, Depends(require_permission(Permission.REMEDIATION_EXECUTE))]
Rejector = Annotated[User, Depends(require_permission(Permission.REMEDIATION_REJECT))]


class ProposalInput(BaseModel):
    investigation_id: UUID
    hypothesis_id: str = Field(min_length=1, max_length=128)
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")


class HashInput(BaseModel):
    plan_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class RollbackHashInput(BaseModel):
    rollback_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class RejectInput(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


@lru_cache(maxsize=1)
def get_remediation_coordinator() -> RemediationCoordinator:
    settings = get_settings()
    provider = (
        SimulatedActionProvider()
        if settings.APP_ENV in ("development", "test") and settings.SIMULATED_REMEDIATION_ENABLED
        else UnconfiguredProductionProvider()
    )
    return RemediationCoordinator(
        PostgresPlanRepository(), provider,
        execution_timeout=settings.REMEDIATION_EXECUTION_TIMEOUT_SECONDS,
        approval_minutes=settings.REMEDIATION_APPROVAL_MINUTES,
    )


Coordinator = Annotated[RemediationCoordinator, Depends(get_remediation_coordinator)]
Knowledge = Annotated[KnowledgeService, Depends(get_knowledge_service)]


async def _context(incident_id: UUID, investigation_id: UUID | None, user: User, session: DbSession) -> tuple[Incident, InvestigationRun, TelemetryService, RCAAnalysis]:
    org = user.organization_id
    async with session.begin():
        await set_tenant_context(session, org)
        incident = await session.scalar(select(Incident).where(Incident.organization_id == org, Incident.id == incident_id))
        if incident is None:
            raise NotFoundError("Incident was not found.")
        query = select(InvestigationRun).where(
            InvestigationRun.organization_id == org,
            InvestigationRun.incident_id == incident_id,
            InvestigationRun.status.in_(("complete", "inconclusive")),
        )
        if investigation_id is not None:
            query = query.where(InvestigationRun.id == investigation_id)
        run = await session.scalar(query.order_by(InvestigationRun.created_at.desc()))
        if run is None or run.report is None:
            raise NotFoundError("Completed investigation was not found.")
        service = await session.scalar(select(TelemetryService).where(TelemetryService.organization_id == org, TelemetryService.id == incident.service_id))
        if service is None:
            raise NotFoundError("Incident service was not found.")
        services = (await session.scalars(select(TelemetryService).where(TelemetryService.organization_id == org))).all()
        names = {item.id: item.name for item in services}
        links = (await session.scalars(select(ServiceDependency).where(ServiceDependency.organization_id == org))).all()
        edges = [(names[link.service_id], names[link.depends_on_id]) for link in links if link.service_id in names and link.depends_on_id in names]
        previous = (await session.scalars(select(Incident.resolution_summary).where(
            Incident.organization_id == org, Incident.service_id == incident.service_id,
            Incident.id != incident_id, Incident.resolution_summary.is_not(None),
        ).limit(20))).all()
        try:
            evidence = [Evidence.model_validate(item) for item in run.evidence or []]
            report = RCAReport.model_validate(run.report)
        except ValueError as exc:
            raise ConflictError("Investigation result is malformed.") from exc
        analysis = rank_investigation(
            incident_id=incident.id, investigation_id=run.id, primary_service=service.name,
            incident_at=incident.first_observed_at, evidence=evidence, report=report,
            findings=(run.findings or [])[:500], edges=edges,
            historical_summaries=[redact(item) for item in previous if item],
        )
        return incident, run, service, analysis


async def _plan(incident_id: UUID, plan_id: UUID, org: UUID, coordinator: RemediationCoordinator) -> RemediationPlan:
    plan = await coordinator.repository.get(org, plan_id)
    if plan is None or plan.incident_id != incident_id:
        raise NotFoundError("Remediation plan was not found.")
    return plan


async def _change(incident_id: UUID, plan_id: UUID, org: UUID, coordinator: RemediationCoordinator, method: str, *args: Any) -> RemediationPlan:
    await _plan(incident_id, plan_id, org, coordinator)
    try:
        return await getattr(coordinator, method)(org, plan_id, *args)
    except LookupError as exc:
        raise NotFoundError("Remediation plan was not found.") from exc
    except ValueError as exc:
        raise ConflictError(str(exc)) from exc


@router.get("/rca", response_model=RCAAnalysis)
async def get_rca(incident_id: UUID, user: Reader, session: DbSession, investigation_id: UUID | None = None) -> RCAAnalysis:
    _, _, _, analysis = await _context(incident_id, investigation_id, user, session)
    return analysis


@router.post("/remediation/plans", response_model=RemediationPlan, status_code=201)
async def propose_plan(incident_id: UUID, body: ProposalInput, user: Proposer, session: DbSession, coordinator: Coordinator, knowledge: Knowledge) -> RemediationPlan:
    incident, run, service, analysis = await _context(incident_id, body.investigation_id, user, session)
    hypothesis = next((item for item in analysis.hypotheses if item.hypothesis_id == body.hypothesis_id), None)
    if hypothesis is None or not hypothesis.supporting_evidence_ids:
        raise ValidationError("Select a hypothesis with cited evidence.")
    try:
        hits = await knowledge.search_hybrid(
            user.organization_id, f"{incident.title} {hypothesis.description}"[:2000],
            service_name=service.name, doc_types=("runbook",), limit=3,
            environment=service.environment, context_chars=4000,
        )
    except Exception as exc:
        raise ExternalServiceError("Runbook search is unavailable.") from exc
    if not hits:
        raise ConflictError("No cited runbook is available for this service and environment.")
    citation = hits[0].chunk
    if isinstance(coordinator.provider, SimulatedActionProvider):
        key = (user.organization_id, service.id)
        if key not in coordinator.provider.services:
            coordinator.provider.inject(user.organization_id, service.id)
    try:
        return await coordinator.propose(
            org=user.organization_id, incident=incident.id, investigation=run.id,
            service_id=service.id, service_name=service.name, hypothesis=hypothesis,
            runbook_chunk_id=citation.chunk_id,
            runbook_source=f"{citation.file_path}#{citation.header_path}",
            actor=user.id, idempotency_key=body.idempotency_key,
        )
    except ValueError as exc:
        raise ConflictError(str(exc)) from exc


@router.get("/remediation/plans", response_model=list[RemediationPlan])
async def list_plans(incident_id: UUID, user: Reader, coordinator: Coordinator) -> list[RemediationPlan]:
    return await coordinator.repository.list_plans(user.organization_id, incident_id)


@router.get("/remediation/plans/{plan_id}", response_model=RemediationPlan)
async def get_plan(incident_id: UUID, plan_id: UUID, user: Reader, coordinator: Coordinator) -> RemediationPlan:
    return await _plan(incident_id, plan_id, user.organization_id, coordinator)


@router.post("/remediation/plans/{plan_id}/request-approval", response_model=RemediationPlan)
async def request_approval(incident_id: UUID, plan_id: UUID, user: Proposer, coordinator: Coordinator) -> RemediationPlan:
    return await _change(incident_id, plan_id, user.organization_id, coordinator, "request_approval", user.id)


@router.post("/remediation/plans/{plan_id}/approve", response_model=RemediationPlan)
async def approve_plan(incident_id: UUID, plan_id: UUID, body: HashInput, user: Approver, coordinator: Coordinator) -> RemediationPlan:
    return await _change(incident_id, plan_id, user.organization_id, coordinator, "approve", user.id, body.plan_hash)


@router.post("/remediation/plans/{plan_id}/reject", response_model=RemediationPlan)
async def reject_plan(incident_id: UUID, plan_id: UUID, body: RejectInput, user: Rejector, coordinator: Coordinator) -> RemediationPlan:
    return await _change(incident_id, plan_id, user.organization_id, coordinator, "reject", user.id, body.reason)


@router.post("/remediation/plans/{plan_id}/execute", response_model=RemediationPlan)
async def execute_plan(incident_id: UUID, plan_id: UUID, body: HashInput, user: Executor, coordinator: Coordinator) -> RemediationPlan:
    return await _change(incident_id, plan_id, user.organization_id, coordinator, "execute", user.id, body.plan_hash)


@router.post("/remediation/plans/{plan_id}/request-rollback", response_model=RemediationPlan)
async def request_rollback(incident_id: UUID, plan_id: UUID, user: Executor, coordinator: Coordinator) -> RemediationPlan:
    return await _change(incident_id, plan_id, user.organization_id, coordinator, "request_rollback", user.id)


@router.post("/remediation/plans/{plan_id}/approve-rollback", response_model=RemediationPlan)
async def approve_rollback(incident_id: UUID, plan_id: UUID, body: RollbackHashInput, user: Approver, coordinator: Coordinator) -> RemediationPlan:
    return await _change(incident_id, plan_id, user.organization_id, coordinator, "approve_rollback", user.id, body.rollback_hash)


@router.post("/remediation/plans/{plan_id}/rollback", response_model=RemediationPlan)
async def rollback_plan(incident_id: UUID, plan_id: UUID, body: RollbackHashInput, user: Executor, coordinator: Coordinator) -> RemediationPlan:
    return await _change(incident_id, plan_id, user.organization_id, coordinator, "rollback", user.id, body.rollback_hash)


@router.get("/remediation/plans/{plan_id}/history")
async def action_history(incident_id: UUID, plan_id: UUID, user: Reader, coordinator: Coordinator) -> list[dict[str, Any]]:
    await _plan(incident_id, plan_id, user.organization_id, coordinator)
    return [event.model_dump(mode="json") for event in await coordinator.repository.history(user.organization_id, plan_id)]


@router.get("/report")
async def incident_report(incident_id: UUID, user: Reader, session: DbSession, coordinator: Coordinator, investigation_id: UUID | None = None) -> dict[str, Any]:
    incident, run, _, analysis = await _context(incident_id, investigation_id, user, session)
    plans = await coordinator.repository.list_plans(user.organization_id, incident_id)
    actions: list[dict[str, Any]] = []
    for plan in plans:
        actions.extend(event.model_dump(mode="json") for event in await coordinator.repository.history(user.organization_id, plan.id))
    lead = analysis.hypotheses[0] if analysis.hypotheses else None
    lessons = ([f"The leading hypothesis is {lead.status.lower()} and cites {len(lead.supporting_evidence_ids)} observations."]
               if lead else ["The investigation did not produce a supported causal hypothesis."])
    prevention = ([f"Collect {item.lower()} before treating this hypothesis as confirmed." for item in lead.missing_evidence]
                  if lead else ["Collect independent telemetry and deployment evidence for the affected service."])
    if analysis.dependencies.potential_blast_radius:
        prevention.append("Add health checks for dependent services in the potential blast radius.")
    return {
        "incident_id": str(incident.id), "investigation_id": str(run.id),
        "summary": {"title": redact(incident.title), "description": redact(incident.description), "severity": incident.severity, "status": incident.status},
        "timeline": [item.model_dump(mode="json") for item in analysis.timeline],
        "affected_services": analysis.dependencies.model_dump(mode="json"),
        "investigation_findings": analysis.findings,
        "ranked_hypotheses": [item.model_dump(mode="json") for item in analysis.hypotheses],
        "supporting_evidence": redact_nested(run.evidence or []),
        "knowledge_references": redact_nested(run.knowledge_refs or []),
        "recommended_remediation": [plan.spec.model_dump(mode="json") for plan in plans],
        "executed_actions": actions,
        "recovery_verification": [{"plan_id": str(plan.id), "result": plan.verification.model_dump(mode="json") if plan.verification else None} for plan in plans],
        "lessons_learned": lessons,
        "prevention_recommendations": prevention,
        "epistemic_status": analysis.epistemic_status,
    }
