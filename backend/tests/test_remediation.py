"""Offline RCA and controlled-remediation safety tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.services.investigations import Evidence, RCAReport
from app.services.rca_engine import analyze_dependencies, rank_investigation
from app.services.remediation import (
    ActionType,
    InMemoryPlanRepository,
    PlanSpec,
    PlanStatus,
    RemediationCoordinator,
    SimulatedActionProvider,
    UnconfiguredProductionProvider,
    validate_action,
    verify_recovery,
)


def analysis(*, contradictory: bool = False):
    now = datetime.now(UTC)
    evidence = [
        Evidence(evidence_id="L1", source="LOKI", summary="Database pool exhaustion", observed_at=now, confidence=0.9),
        Evidence(evidence_id="M1", source="PROMETHEUS", summary="Database connection pool saturation", observed_at=now, confidence=0.9),
    ]
    if contradictory:
        evidence.append(Evidence(evidence_id="T1", source="TEMPO", summary="Database healthy", observed_at=now, confidence=0.8))
    report = RCAReport.model_validate({
        "status": "VERIFIED", "root_cause": "Database pool exhaustion",
        "hypotheses": [{"description": "Database pool exhaustion", "supporting_evidence_ids": ["L1", "M1"],
                        "contradicting_evidence_ids": ["T1"] if contradictory else [], "confidence": 0.9}],
    })
    return rank_investigation(
        incident_id=uuid4(), investigation_id=uuid4(), primary_service="order-service",
        incident_at=now, evidence=evidence, report=report, findings=[],
        edges=[("order-service", "payment-service"), ("checkout-service", "order-service")],
        historical_summaries=["Database pool exhaustion"],
    )


def test_confidence_and_dependency_analysis() -> None:
    verified = analysis()
    opposed = analysis(contradictory=True)
    assert verified.confirmed_root_cause_id == "reported-1"
    assert opposed.confirmed_root_cause_id is None
    assert opposed.hypotheses[0].confidence_score < verified.hypotheses[0].confidence_score
    assert verified.dependencies.upstream == ["payment-service"]
    assert verified.dependencies.downstream == ["checkout-service"]
    assert "checkout-service" in verified.dependencies.potential_blast_radius
    cycle = analyze_dependencies("a", [("a", "b"), ("b", "a")], [])
    assert cycle.upstream == ["b"]


def test_invalid_actions_and_recovery() -> None:
    with pytest.raises(ValueError):
        validate_action(ActionType.RESTART_MOCK_SERVICE, {"shell": "echo unsafe"})
    with pytest.raises(ValueError):
        PlanSpec(action_type="arbitrary_shell", target_service_id=uuid4(), target_service_name="order-service",
                 parameters={}, root_cause_reference="h", runbook_chunk_id="c", runbook_source_reference="runbook.md#h",
                 expected_outcome="healthy", required_permissions=["remediation:approve"], risk_level="high",
                 prerequisites=["review"], verification_steps=["measure"], rollback_plan="restore")
    assert verify_recovery(None, None).status == "inconclusive"


@pytest.mark.asyncio
async def test_approval_execution_idempotency_and_rollback() -> None:
    org, actor, approver, executor, service = (uuid4() for _ in range(5))
    repository = InMemoryPlanRepository()
    provider = SimulatedActionProvider()
    provider.inject(org, service)
    coordinator = RemediationCoordinator(repository, provider)
    hypothesis = analysis().hypotheses[0]
    kwargs = dict(org=org, incident=uuid4(), investigation=uuid4(), service_id=service,
                  service_name="order-service", hypothesis=hypothesis,
                  runbook_chunk_id="chunk-1", runbook_source="runbook.md#database",
                  actor=actor, idempotency_key="request-1")
    plan = await coordinator.propose(**kwargs)
    assert (await coordinator.propose(**kwargs)).id == plan.id
    with pytest.raises(LookupError):
        await coordinator._require(uuid4(), plan.id)
    with pytest.raises(ValueError):
        await coordinator.execute(org, plan.id, executor, plan.plan_hash)
    await coordinator.request_approval(org, plan.id, actor)
    with pytest.raises(ValueError):
        await coordinator.approve(org, plan.id, actor, plan.plan_hash)
    with pytest.raises(ValueError):
        await coordinator.approve(org, plan.id, approver, "0" * 64)
    await coordinator.approve(org, plan.id, approver, plan.plan_hash)
    results = await asyncio.gather(
        coordinator.execute(org, plan.id, executor, plan.plan_hash),
        coordinator.execute(org, plan.id, executor, plan.plan_hash), return_exceptions=True,
    )
    assert sum(isinstance(item, ValueError) for item in results) == 1
    completed = next(item for item in results if not isinstance(item, BaseException))
    assert completed.status == PlanStatus.COMPLETED
    assert completed.verification is not None and completed.verification.status == "recovered"
    requested = await coordinator.request_rollback(org, plan.id, executor)
    assert requested.rollback_hash
    with pytest.raises(ValueError):
        await coordinator.rollback(org, plan.id, executor, requested.rollback_hash)
    await coordinator.approve_rollback(org, plan.id, approver, requested.rollback_hash)
    rolled_back = await coordinator.rollback(org, plan.id, executor, requested.rollback_hash)
    assert rolled_back.status == PlanStatus.ROLLED_BACK
    assert provider.services[(org, service)].failed
    with pytest.raises(ValueError):
        await coordinator.rollback(org, plan.id, executor, requested.rollback_hash)
    assert len(await repository.history(org, plan.id)) >= 8


@pytest.mark.asyncio
async def test_fail_closed_provider_and_expired_approval() -> None:
    org, actor, approver, service = (uuid4() for _ in range(4))
    repository = InMemoryPlanRepository()
    now = datetime.now(UTC)
    current = [now]
    coordinator = RemediationCoordinator(repository, UnconfiguredProductionProvider(), clock=lambda: current[0])
    plan = await coordinator.propose(org=org, incident=uuid4(), investigation=uuid4(), service_id=service,
                                     service_name="order-service", hypothesis=analysis().hypotheses[0],
                                     runbook_chunk_id="chunk-1", runbook_source="runbook.md#database",
                                     actor=actor, idempotency_key="request-1")
    await coordinator.request_approval(org, plan.id, actor)
    await coordinator.approve(org, plan.id, approver, plan.plan_hash)
    current[0] = now + timedelta(minutes=31)
    with pytest.raises(ValueError):
        await coordinator.execute(org, plan.id, actor, plan.plan_hash)
    current[0] = now
    failed = await coordinator.execute(org, plan.id, actor, plan.plan_hash)
    assert failed.status == PlanStatus.FAILED
    assert failed.execution_result == {"error_type": "RuntimeError"}


@pytest.mark.asyncio
async def test_api_rejects_unauthorized_approval_and_cross_tenant_plan() -> None:
    from httpx import ASGITransport, AsyncClient

    from app.api.v1.endpoints.remediation import get_remediation_coordinator
    from app.dependencies.auth import get_current_user
    from app.main import app
    from app.models.user import User, UserRole

    org, actor, service, incident, investigation = (uuid4() for _ in range(5))
    user = User(id=uuid4(), organization_id=org, full_name="Reviewer",
                email="reviewer@example.test", password_hash="unused", role=UserRole.VIEWER)
    coordinator = RemediationCoordinator(InMemoryPlanRepository(), SimulatedActionProvider())
    plan = await coordinator.propose(org=org, incident=incident, investigation=investigation,
                                     service_id=service, service_name="order-service",
                                     hypothesis=analysis().hypotheses[0], runbook_chunk_id="chunk-1",
                                     runbook_source="runbook.md#database", actor=actor,
                                     idempotency_key="request-1")
    await coordinator.request_approval(org, plan.id, actor)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_remediation_coordinator] = lambda: coordinator
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            path = f"/api/v1/incidents/{incident}/remediation/plans/{plan.id}"
            denied = await client.post(path + "/approve", json={"plan_hash": plan.plan_hash})
            assert denied.status_code == 403
            allowed = await client.get(path)
            assert allowed.status_code == 200
            user.organization_id = uuid4()
            hidden = await client.get(path)
            assert hidden.status_code == 404
            user.organization_id = org
            hidden_incident = await client.get(f"/api/v1/incidents/{uuid4()}/remediation/plans/{plan.id}")
            assert hidden_incident.status_code == 404
    finally:
        app.dependency_overrides.clear()
