"""
OpsPilot – SQLAlchemy ORM Models Registry
==========================================
Importing this package registers all active ORM models onto ``Base.metadata``
for Alembic migration discovery in Step 4 without circular imports.
"""

from __future__ import annotations

from app.models.anomaly import AnomalyEvent, AnomalyModel, AnomalyMonitor
from app.models.incident import (
    Incident,
    IncidentComment,
    IncidentCorrelation,
    IncidentEvent,
    IncidentHistory,
    IncidentNotification,
    ServiceDependency,
)
from app.models.investigation import InvestigationRun
from app.models.knowledge import KnowledgeRecord
from app.models.organization import Organization
from app.models.remediation import RemediationAuditRow, RemediationPlanRow
from app.models.telemetry import TelemetryDeployment, TelemetryService
from app.models.user import User, UserRole
from app.models.user_session import UserSession

__all__ = [
    "AnomalyEvent",
    "AnomalyModel",
    "AnomalyMonitor",
    "Incident",
    "IncidentComment",
    "IncidentCorrelation",
    "IncidentEvent",
    "IncidentHistory",
    "IncidentNotification",
    "InvestigationRun",
    "KnowledgeRecord",
    "ServiceDependency",
    "Organization",
    "RemediationAuditRow",
    "RemediationPlanRow",
    "TelemetryDeployment",
    "TelemetryService",
    "User",
    "UserRole",
    "UserSession",
]
