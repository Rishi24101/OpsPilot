"""Policy and grouping invariants for incident ingestion."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from app.services.incidents import TRANSITIONS, correlates, fingerprint, severity


def test_fingerprint_stable_and_scope_bound() -> None:
    org, service, event = uuid4(), uuid4(), uuid4()
    assert fingerprint(org, service, event) == fingerprint(org, service, event)
    assert fingerprint(org, service, event) != fingerprint(uuid4(), service, event)


def test_correlation_requires_same_service_and_recent_overlap() -> None:
    service, now = uuid4(), datetime.now(UTC)
    incident = SimpleNamespace(
        service_id=service, status="DETECTED", first_observed_at=now, last_observed_at=now
    )
    anomaly = SimpleNamespace(
        service_id=service,
        window_start=now + timedelta(minutes=4),
        last_seen_at=now + timedelta(minutes=4),
    )
    assert correlates(incident, anomaly)
    anomaly.window_start = now + timedelta(minutes=6)
    anomaly.last_seen_at = anomaly.window_start
    assert not correlates(incident, anomaly)
    anomaly.window_start = now
    anomaly.last_seen_at = now
    anomaly.service_id = uuid4()
    assert not correlates(incident, anomaly)


def test_severity_uses_canonical_priority_and_business_impact() -> None:
    service = SimpleNamespace(criticality="critical")
    anomaly = SimpleNamespace(snapshot={"values": {"error_rate": 0.3}}, severity="major")
    assert severity(service, anomaly) == "P1"
    service.criticality = "low"
    assert severity(service, anomaly) == "P2"


def test_transitions_reject_direct_resolution_and_allow_reopening() -> None:
    assert "RESOLVED" not in TRANSITIONS["DETECTED"]
    assert "RESOLVED" in TRANSITIONS["VERIFYING"]
    assert "INVESTIGATING" in TRANSITIONS["RESOLVED"]
