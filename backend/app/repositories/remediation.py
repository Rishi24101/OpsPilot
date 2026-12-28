"""PostgreSQL remediation adapter with transaction-local tenant isolation."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db.session import get_session_factory, set_tenant_context
from app.models.remediation import RemediationAuditRow, RemediationPlanRow
from app.services.remediation import AuditEvent, PlanStatus, RemediationPlan


def _plan(row: RemediationPlanRow) -> RemediationPlan:
    return RemediationPlan.model_validate(row.body)


def _audit(row: RemediationAuditRow) -> AuditEvent:
    return AuditEvent(plan_id=row.plan_id, organization_id=row.organization_id,
                      incident_id=row.incident_id, actor_id=row.actor_id, kind=row.kind,
                      status=PlanStatus(row.status), detail=row.detail, at=row.created_at)


class PostgresPlanRepository:
    async def create(self, plan: RemediationPlan, actor: UUID) -> RemediationPlan:
        try:
            async with get_session_factory()() as session, session.begin():
                await set_tenant_context(session, plan.organization_id)
                existing = await session.scalar(select(RemediationPlanRow).where(
                    RemediationPlanRow.organization_id == plan.organization_id,
                    RemediationPlanRow.incident_id == plan.incident_id,
                    RemediationPlanRow.idempotency_key == plan.idempotency_key,
                ))
                if existing:
                    if existing.plan_hash != plan.plan_hash:
                        raise ValueError("Idempotency key was reused for a different plan.")
                    return _plan(existing)
                session.add(RemediationPlanRow(
                    id=plan.id, organization_id=plan.organization_id, incident_id=plan.incident_id,
                    investigation_id=plan.investigation_id, idempotency_key=plan.idempotency_key,
                    status=plan.status.value, plan_hash=plan.plan_hash,
                    body=plan.model_dump(mode="json"),
                ))
                session.add(RemediationAuditRow(
                    organization_id=plan.organization_id, incident_id=plan.incident_id,
                    plan_id=plan.id, actor_id=actor, kind="proposed", status=plan.status.value,
                    detail={},
                ))
                return plan
        except IntegrityError as exc:
            raise ValueError("Remediation idempotency key or referenced incident is invalid.") from exc

    async def get(self, org: UUID, plan_id: UUID) -> RemediationPlan | None:
        async with get_session_factory()() as session, session.begin():
            await set_tenant_context(session, org)
            row = await session.scalar(select(RemediationPlanRow).where(
                RemediationPlanRow.organization_id == org, RemediationPlanRow.id == plan_id,
            ))
            return _plan(row) if row else None

    async def list_plans(self, org: UUID, incident_id: UUID) -> list[RemediationPlan]:
        async with get_session_factory()() as session, session.begin():
            await set_tenant_context(session, org)
            rows = await session.scalars(select(RemediationPlanRow).where(
                RemediationPlanRow.organization_id == org,
                RemediationPlanRow.incident_id == incident_id,
            ).order_by(RemediationPlanRow.created_at.desc()).limit(100))
            return [_plan(row) for row in rows]

    async def change(self, org: UUID, plan_id: UUID, expected: set[PlanStatus], changes: dict[str, Any], *, actor: UUID | None, kind: str, detail: dict[str, Any] | None = None) -> RemediationPlan:
        async with get_session_factory()() as session, session.begin():
            await set_tenant_context(session, org)
            row = await session.scalar(select(RemediationPlanRow).where(
                RemediationPlanRow.organization_id == org, RemediationPlanRow.id == plan_id,
            ).with_for_update())
            if row is None:
                raise LookupError("Remediation plan was not found.")
            if PlanStatus(row.status) not in expected:
                raise ValueError("Remediation plan state changed or transition is invalid.")
            old = _plan(row)
            updated = RemediationPlan.model_validate({**old.model_dump(mode="python"), **changes})
            row.body = updated.model_dump(mode="json")
            row.status = updated.status.value
            session.add(RemediationAuditRow(
                organization_id=org, incident_id=old.incident_id, plan_id=plan_id,
                actor_id=actor, kind=kind, status=updated.status.value, detail=detail or {},
            ))
            return updated

    async def history(self, org: UUID, plan_id: UUID) -> list[AuditEvent]:
        async with get_session_factory()() as session, session.begin():
            await set_tenant_context(session, org)
            rows = await session.scalars(select(RemediationAuditRow).where(
                RemediationAuditRow.organization_id == org, RemediationAuditRow.plan_id == plan_id,
            ).order_by(RemediationAuditRow.created_at).limit(500))
            return [_audit(row) for row in rows]
