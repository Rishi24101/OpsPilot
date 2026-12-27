"""Tenant-scoped immutable remediation specification and append-only audit history."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKeyConstraint, Index, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class RemediationPlanRow(Base):
    __tablename__ = "remediation_plans"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_remediation_plans_org_id"),
        UniqueConstraint("organization_id", "incident_id", "idempotency_key", name="uq_remediation_plan_idempotency"),
        ForeignKeyConstraint(["organization_id", "incident_id"], ["incidents.organization_id", "incidents.id"], ondelete="CASCADE", name="fk_remediation_plan_incident"),
        ForeignKeyConstraint(["organization_id", "investigation_id"], ["investigation_runs.organization_id", "investigation_runs.id"], name="fk_remediation_plan_investigation"),
        Index("ix_remediation_plans_incident", "organization_id", "incident_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID]
    incident_id: Mapped[UUID]
    investigation_id: Mapped[UUID]
    idempotency_key: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32))
    plan_hash: Mapped[str] = mapped_column(String(64))
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RemediationAuditRow(Base):
    __tablename__ = "remediation_audit"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "plan_id"], ["remediation_plans.organization_id", "remediation_plans.id"], ondelete="CASCADE", name="fk_remediation_audit_plan"),
        Index("ix_remediation_audit_plan", "organization_id", "plan_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID]
    incident_id: Mapped[UUID]
    plan_id: Mapped[UUID]
    actor_id: Mapped[UUID | None]
    kind: Mapped[str] = mapped_column(String(48))
    status: Mapped[str] = mapped_column(String(32))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
