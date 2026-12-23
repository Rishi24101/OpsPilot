"""Tenant-scoped incident records and append-only collaboration history."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ServiceDependency(Base):
    __tablename__ = "service_dependencies"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "service_id"],
            ["telemetry_services.organization_id", "telemetry_services.id"],
            ondelete="CASCADE",
            name="fk_telemetry_services_service_id",
        ),
        ForeignKeyConstraint(
            ["organization_id", "depends_on_id"],
            ["telemetry_services.organization_id", "telemetry_services.id"],
            ondelete="CASCADE",
            name="fk_telemetry_services_depends_on_id",
        ),
    )

    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    service_id: Mapped[UUID] = mapped_column(primary_key=True)
    depends_on_id: Mapped[UUID] = mapped_column(primary_key=True)


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_incidents_org_id"),
        UniqueConstraint("organization_id", "fingerprint", name="uq_incidents_fingerprint"),
        ForeignKeyConstraint(
            ["organization_id", "service_id"],
            ["telemetry_services.organization_id", "telemetry_services.id"],
            name="fk_telemetry_services_service_id",
        ),
        ForeignKeyConstraint(
            ["organization_id", "assigned_user_id"],
            ["users.organization_id", "users.id"],
            name="fk_users_assigned_user_id",
        ),
        Index("ix_incidents_list", "organization_id", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID]
    service_id: Mapped[UUID]
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    severity: Mapped[str] = mapped_column(String(2))
    status: Mapped[str] = mapped_column(String(24), default="DETECTED")
    fingerprint: Mapped[UUID]
    assigned_user_id: Mapped[UUID | None]
    first_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_summary: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IncidentEvent(Base):
    __tablename__ = "incident_events"
    __table_args__ = (
        UniqueConstraint("organization_id", "anomaly_id", name="uq_incident_events_anomaly"),
        ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["incidents.organization_id", "incidents.id"],
            ondelete="CASCADE",
            name="fk_incidents_incident_id",
        ),
        ForeignKeyConstraint(
            ["organization_id", "anomaly_id"],
            ["anomaly_events.organization_id", "anomaly_events.id"],
            name="fk_anomaly_events_anomaly_id",
        ),
        Index("ix_incident_events_incident", "organization_id", "incident_id", "observed_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID]
    incident_id: Mapped[UUID]
    anomaly_id: Mapped[UUID | None]
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    explanation: Mapped[str] = mapped_column(Text)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class IncidentHistory(Base):
    __tablename__ = "incident_history"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["incidents.organization_id", "incidents.id"],
            ondelete="CASCADE",
            name="fk_incidents_incident_id",
        ),
        ForeignKeyConstraint(
            ["organization_id", "actor_id"],
            ["users.organization_id", "users.id"],
            name="fk_users_actor_id",
        ),
        Index("ix_incident_history_time", "organization_id", "incident_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID]
    incident_id: Mapped[UUID]
    actor_id: Mapped[UUID | None]
    kind: Mapped[str] = mapped_column(String(32))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IncidentComment(Base):
    __tablename__ = "incident_comments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["incidents.organization_id", "incidents.id"],
            ondelete="CASCADE",
            name="fk_incidents_incident_id",
        ),
        ForeignKeyConstraint(
            ["organization_id", "author_id"],
            ["users.organization_id", "users.id"],
            name="fk_users_author_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID]
    incident_id: Mapped[UUID]
    author_id: Mapped[UUID]
    body: Mapped[str] = mapped_column(Text)
    internal: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IncidentCorrelation(Base):
    __tablename__ = "incident_correlations"
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "incident_id", "related_id", name="uq_incident_correlation"
        ),
        ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["incidents.organization_id", "incidents.id"],
            ondelete="CASCADE",
            name="fk_incidents_incident_id",
        ),
        ForeignKeyConstraint(
            ["organization_id", "related_id"],
            ["incidents.organization_id", "incidents.id"],
            ondelete="CASCADE",
            name="fk_incidents_related_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID]
    incident_id: Mapped[UUID]
    related_id: Mapped[UUID]
    explanation: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IncidentNotification(Base):
    __tablename__ = "incident_notifications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "incident_id"],
            ["incidents.organization_id", "incidents.id"],
            name="fk_incidents_incident_id",
            ondelete="CASCADE",
        ),
        Index("ix_incident_notifications_pending", "organization_id", "delivered_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID]
    incident_id: Mapped[UUID]
    kind: Mapped[str] = mapped_column(String(32))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
