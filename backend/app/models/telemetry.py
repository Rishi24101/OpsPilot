"""Service identity and deployment metadata. Raw signals remain in their stores."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TelemetryService(Base):
    __tablename__ = "telemetry_services"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_telemetry_services_org_id"),
        UniqueConstraint(
            "organization_id", "name", "environment", name="uq_telemetry_services_identity"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(32))
    environment: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(Text, default="")
    criticality: Mapped[str] = mapped_column(String(16), default="medium")
    owner: Mapped[str | None] = mapped_column(String(120))
    health: Mapped[str] = mapped_column(String(16), default="unknown")
    deployment_version: Mapped[str | None] = mapped_column(String(64))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TelemetryDeployment(Base):
    __tablename__ = "telemetry_deployments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "service_id"],
            ["telemetry_services.organization_id", "telemetry_services.id"],
            name="fk_telemetry_deployments_tenant_service",
            ondelete="CASCADE",
        ),
        Index(
            "ix_telemetry_deployments_service_time", "organization_id", "service_id", "deployed_at"
        ),
    )

    organization_id: Mapped[UUID] = mapped_column(primary_key=True)
    service_id: Mapped[UUID] = mapped_column(primary_key=True)
    event_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[str] = mapped_column(String(64))
    deployed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
