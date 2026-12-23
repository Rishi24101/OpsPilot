"""Deterministic classification, correlation and lifecycle rules."""

from datetime import timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from app.models.anomaly import AnomalyEvent
from app.models.incident import Incident
from app.models.telemetry import TelemetryService

CORRELATION_WINDOW = timedelta(minutes=5)
TERMINAL = {"RESOLVED", "CLOSED"}
TRANSITIONS: dict[str, frozenset[str]] = {
    "DETECTED": frozenset({"INVESTIGATING", "ESCALATED", "FAILED"}),
    "INVESTIGATING": frozenset({"DIAGNOSED", "ESCALATED", "FAILED"}),
    "DIAGNOSED": frozenset({"REMEDIATION_PENDING", "ESCALATED", "FAILED"}),
    "REMEDIATION_PENDING": frozenset({"REMEDIATING", "INVESTIGATING", "ESCALATED", "FAILED"}),
    "REMEDIATING": frozenset({"VERIFYING", "ESCALATED", "FAILED"}),
    "VERIFYING": frozenset({"RESOLVED", "REMEDIATING", "ESCALATED", "FAILED"}),
    "ESCALATED": frozenset({"INVESTIGATING", "FAILED"}),
    "FAILED": frozenset({"INVESTIGATING", "ESCALATED"}),
    "RESOLVED": frozenset({"INVESTIGATING", "CLOSED"}),
    "CLOSED": frozenset({"INVESTIGATING"}),
}


def severity(service: TelemetryService, anomaly: AnomalyEvent) -> str:
    """P1–P4 policy based on service tier and observed failure evidence."""
    snapshot = anomaly.snapshot.get("values", {})
    error = float(snapshot.get("error_rate") or 0)
    business = max(
        float(snapshot.get("order_failure_rate") or 0),
        float(snapshot.get("payment_failure_rate") or 0),
    )
    impact = error >= 0.2 or business >= 0.1 or anomaly.severity == "critical"
    if service.criticality == "critical" and impact:
        return "P1"
    if impact or (service.criticality == "critical" and error >= 0.05):
        return "P2"
    if anomaly.severity in {"major", "high"} or error >= 0.01:
        return "P3"
    return "P4"


def fingerprint(organization: UUID, service: UUID, anomaly: UUID) -> UUID:
    return uuid5(NAMESPACE_URL, f"opspilot:incident:{organization}:{service}:{anomaly}")


def correlates(incident: Incident, anomaly: AnomalyEvent) -> bool:
    """Same service and overlapping recent time are required for automatic grouping."""
    return (
        incident.service_id == anomaly.service_id
        and incident.status not in TERMINAL
        and incident.last_observed_at >= anomaly.window_start - CORRELATION_WINDOW
        and incident.first_observed_at <= anomaly.last_seen_at + CORRELATION_WINDOW
    )
