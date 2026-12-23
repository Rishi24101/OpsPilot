"""Tenant-bound monitors, model runs and persisted anomaly episodes."""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


def service_reference() -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["organization_id", "service_id"],
        ["telemetry_services.organization_id", "telemetry_services.id"],
        ondelete="CASCADE",
    )


class AnomalyMonitor(Base):
    __tablename__ = "anomaly_monitors"
    __table_args__ = (
        service_reference(),
        CheckConstraint("minutes IN (1, 5, 15)", name="interval"),
    )

    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    service_id: Mapped[UUID] = mapped_column(primary_key=True)
    minutes: Mapped[int] = mapped_column(primary_key=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    last_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    anomaly_streak: Mapped[int] = mapped_column(default=0)
    clear_streak: Mapped[int] = mapped_column(default=0)


class AnomalyModel(Base):
    __tablename__ = "anomaly_models"
    __table_args__ = (
        service_reference(),
        CheckConstraint("minutes IN (1, 5, 15)", name="interval"),
        CheckConstraint("status IN ('queued','running','succeeded','failed')", name="status"),
        UniqueConstraint(
            "organization_id", "service_id", "minutes", "id", name="uq_anomaly_models_scope_id"
        ),
        Index(
            "ix_anomaly_models_service_interval",
            "organization_id",
            "service_id",
            "minutes",
            "created_at",
        ),
        Index(
            "uq_anomaly_models_pending",
            "organization_id",
            "service_id",
            "minutes",
            unique=True,
            postgresql_where=text("status IN ('queued','running')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID]
    service_id: Mapped[UUID]
    minutes: Mapped[int]
    status: Mapped[str] = mapped_column(String(16))
    requested: Mapped[dict[str, Any]] = mapped_column(JSONB)
    artifact: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    evaluation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    threshold: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AnomalyEvent(Base):
    __tablename__ = "anomaly_events"
    __table_args__ = (
        service_reference(),
        CheckConstraint("minutes IN (1, 5, 15)", name="interval"),
        UniqueConstraint("organization_id", "id", name="uq_anomaly_events_org_id"),
        UniqueConstraint("organization_id", "fingerprint", name="uq_anomaly_events_fingerprint"),
        ForeignKeyConstraint(
            ["organization_id", "service_id", "minutes", "model_version"],
            [
                "anomaly_models.organization_id",
                "anomaly_models.service_id",
                "anomaly_models.minutes",
                "anomaly_models.id",
            ],
            name="fk_anomaly_events_tenant_model",
        ),
        Index("ix_anomaly_events_service_time", "organization_id", "service_id", "detected_at"),
        Index(
            "uq_anomaly_events_active",
            "organization_id",
            "service_id",
            "minutes",
            unique=True,
            postgresql_where=text("recovered_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID]
    service_id: Mapped[UUID]
    minutes: Mapped[int]
    fingerprint: Mapped[UUID]
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    recovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    severity: Mapped[str] = mapped_column(String(16))
    transition: Mapped[str] = mapped_column(String(24))
    method: Mapped[str] = mapped_column(String(32))
    occurrences: Mapped[int] = mapped_column(default=1)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    violations: Mapped[list[str]] = mapped_column(JSONB)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)
    score: Mapped[float | None] = mapped_column(Float)
    model_version: Mapped[UUID | None]
