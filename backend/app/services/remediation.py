"""Allowlisted remediation plans, human approvals, simulation and recovery checks."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.services.model_provider import redact
from app.services.rca_engine import RankedHypothesis


class ActionType(StrEnum):
    RESTART_MOCK_SERVICE = "restart_mock_service"
    RESET_INJECTED_FAILURE = "reset_injected_failure"
    RESTORE_KNOWN_GOOD_CONFIGURATION = "restore_known_good_configuration"
    ADJUST_SIMULATED_CAPACITY = "adjust_simulated_capacity"
    DISABLE_SIMULATED_FAULTY_FEATURE = "disable_simulated_faulty_feature"


class PlanStatus(StrEnum):
    PROPOSED = "proposed"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTING = "executing"
    VERIFICATION = "verification"
    COMPLETED = "completed"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"


class RestartParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    graceful: bool = True


class ResetFailureParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario_id: UUID | None = None


class RestoreConfigurationParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    known_good_version: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class AdjustCapacityParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    replicas: int = Field(ge=1, le=10)


class DisableFeatureParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feature: Literal["experimental_checkout", "payment_retry", "inventory_cache"]


PARAMETERS: dict[ActionType, type[BaseModel]] = {
    ActionType.RESTART_MOCK_SERVICE: RestartParameters,
    ActionType.RESET_INJECTED_FAILURE: ResetFailureParameters,
    ActionType.RESTORE_KNOWN_GOOD_CONFIGURATION: RestoreConfigurationParameters,
    ActionType.ADJUST_SIMULATED_CAPACITY: AdjustCapacityParameters,
    ActionType.DISABLE_SIMULATED_FAULTY_FEATURE: DisableFeatureParameters,
}


def validate_action(action: ActionType, parameters: dict[str, Any]) -> dict[str, Any]:
    """Reject arbitrary keys, commands, URLs and unbounded action parameters."""
    try:
        schema = PARAMETERS[ActionType(action)]
    except (ValueError, KeyError) as exc:
        raise ValueError("Action is not in the approved registry.") from exc
    try:
        return schema.model_validate(parameters).model_dump(mode="json")
    except ValidationError as exc:
        raise ValueError("Action parameters do not match the approved registry.") from exc


class RecoverySignals(BaseModel):
    error_rate: float = Field(ge=0, le=1)
    p95_ms: float = Field(ge=0)
    cpu_fraction: float = Field(ge=0, le=1)
    memory_fraction: float = Field(ge=0, le=1)
    healthy: bool
    observed_at: datetime


class VerificationResult(BaseModel):
    status: Literal["recovered", "failed", "inconclusive"]
    reasons: list[str]
    before: RecoverySignals | None
    after: RecoverySignals | None


def verify_recovery(before: RecoverySignals | None, after: RecoverySignals | None) -> VerificationResult:
    if before is None or after is None:
        return VerificationResult(status="inconclusive", reasons=["Pre- or post-action telemetry is missing."], before=before, after=after)
    reasons = []
    if not after.healthy:
        reasons.append("Incident-specific health check remains unhealthy.")
    if after.error_rate > max(0.01, before.error_rate * 0.5):
        reasons.append("Error rate did not recover sufficiently.")
    latency_bound = min(300.0, before.p95_ms * 0.8) if before.p95_ms > 300 else max(300.0, before.p95_ms * 1.2)
    if after.p95_ms > latency_bound:
        reasons.append("P95 latency remains above the recovery bound.")
    if after.cpu_fraction > 0.9 or after.memory_fraction > 0.9:
        reasons.append("Resource utilization remains saturated.")
    return VerificationResult(status="failed" if reasons else "recovered", reasons=reasons,
                              before=before, after=after)


class PlanSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_type: ActionType
    target_service_id: UUID
    target_service_name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")
    parameters: dict[str, Any]
    root_cause_reference: str = Field(min_length=1, max_length=128)
    runbook_chunk_id: str = Field(min_length=1, max_length=128)
    runbook_source_reference: str = Field(min_length=1, max_length=512)
    expected_outcome: str = Field(min_length=1, max_length=500)
    required_permissions: list[str] = Field(min_length=1, max_length=4)
    risk_level: Literal["low", "medium", "high"]
    prerequisites: list[str] = Field(min_length=1, max_length=10)
    verification_steps: list[str] = Field(min_length=1, max_length=10)
    rollback_plan: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def allowlisted_parameters(self) -> PlanSpec:
        self.parameters = validate_action(self.action_type, self.parameters)
        return self


class RemediationPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    organization_id: UUID
    incident_id: UUID
    investigation_id: UUID
    idempotency_key: str = Field(min_length=1, max_length=128)
    spec: PlanSpec
    plan_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: PlanStatus = PlanStatus.PROPOSED
    proposed_by: UUID
    approved_by: UUID | None = None
    approved_at: datetime | None = None
    approval_expires_at: datetime | None = None
    rollback_requested_at: datetime | None = None
    rollback_requested_by: UUID | None = None
    rollback_approved_by: UUID | None = None
    rollback_approved_at: datetime | None = None
    rollback_approval_expires_at: datetime | None = None
    rollback_hash: str | None = None
    executed_at: datetime | None = None
    execution_result: dict[str, Any] | None = None
    verification: VerificationResult | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class AuditEvent(BaseModel):
    plan_id: UUID
    organization_id: UUID
    incident_id: UUID
    actor_id: UUID | None
    kind: str
    status: PlanStatus
    detail: dict[str, Any] = Field(default_factory=dict)
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def plan_hash(org: UUID, incident: UUID, investigation: UUID, spec: PlanSpec) -> str:
    payload = {"organization_id": str(org), "incident_id": str(incident),
               "investigation_id": str(investigation), "spec": spec.model_dump(mode="json")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def rollback_hash(plan: RemediationPlan, requested_at: datetime) -> str:
    return hashlib.sha256(f"{plan.plan_hash}:rollback:{plan.id}:{requested_at.isoformat()}".encode()).hexdigest()


class PlanRepository(Protocol):
    async def create(self, plan: RemediationPlan, actor: UUID) -> RemediationPlan: ...
    async def get(self, org: UUID, plan_id: UUID) -> RemediationPlan | None: ...
    async def list_plans(self, org: UUID, incident_id: UUID) -> list[RemediationPlan]: ...
    async def change(self, org: UUID, plan_id: UUID, expected: set[PlanStatus], changes: dict[str, Any], *, actor: UUID | None, kind: str, detail: dict[str, Any] | None = None) -> RemediationPlan: ...
    async def history(self, org: UUID, plan_id: UUID) -> list[AuditEvent]: ...


class InMemoryPlanRepository:
    """Explicit network-free adapter used by tests and local simulation fixtures."""

    def __init__(self) -> None:
        self.rows: dict[tuple[UUID, UUID], RemediationPlan] = {}
        self.events: list[AuditEvent] = []
        self.lock = asyncio.Lock()

    async def create(self, plan: RemediationPlan, actor: UUID) -> RemediationPlan:
        async with self.lock:
            for old in self.rows.values():
                if old.organization_id == plan.organization_id and old.incident_id == plan.incident_id and old.idempotency_key == plan.idempotency_key:
                    if old.plan_hash != plan.plan_hash:
                        raise ValueError("Idempotency key was reused for a different plan.")
                    return old
            self.rows[(plan.organization_id, plan.id)] = plan
            self.events.append(AuditEvent(plan_id=plan.id, organization_id=plan.organization_id, incident_id=plan.incident_id, actor_id=actor, kind="proposed", status=plan.status))
            return plan

    async def get(self, org: UUID, plan_id: UUID) -> RemediationPlan | None:
        return self.rows.get((org, plan_id))

    async def list_plans(self, org: UUID, incident_id: UUID) -> list[RemediationPlan]:
        return [row for row in self.rows.values() if row.organization_id == org and row.incident_id == incident_id]

    async def change(self, org: UUID, plan_id: UUID, expected: set[PlanStatus], changes: dict[str, Any], *, actor: UUID | None, kind: str, detail: dict[str, Any] | None = None) -> RemediationPlan:
        async with self.lock:
            old = self.rows.get((org, plan_id))
            if old is None:
                raise LookupError("Remediation plan was not found.")
            if old.status not in expected:
                raise ValueError("Remediation plan state changed or transition is invalid.")
            updated = RemediationPlan.model_validate({**old.model_dump(mode="python"), **changes})
            self.rows[(org, plan_id)] = updated
            self.events.append(AuditEvent(plan_id=plan_id, organization_id=org, incident_id=old.incident_id, actor_id=actor, kind=kind, status=updated.status, detail=detail or {}))
            return updated

    async def history(self, org: UUID, plan_id: UUID) -> list[AuditEvent]:
        return [event for event in self.events if event.organization_id == org and event.plan_id == plan_id]


class ActionProvider(Protocol):
    async def observe(self, plan: RemediationPlan) -> RecoverySignals | None: ...
    async def execute(self, plan: RemediationPlan) -> dict[str, Any]: ...
    async def rollback(self, plan: RemediationPlan) -> dict[str, Any]: ...


class UnconfiguredProductionProvider:
    """Fail closed until an explicitly authorized infrastructure adapter is installed."""

    async def observe(self, plan: RemediationPlan) -> RecoverySignals | None:
        raise RuntimeError("No production remediation adapter is configured.")

    async def execute(self, plan: RemediationPlan) -> dict[str, Any]:
        raise RuntimeError("No production remediation adapter is configured.")

    async def rollback(self, plan: RemediationPlan) -> dict[str, Any]:
        raise RuntimeError("No production remediation adapter is configured.")


class SimulatedService(BaseModel):
    failed: bool = False
    configuration_version: str = "v1"
    replicas: int = 1
    disabled_features: set[str] = Field(default_factory=set)


class SimulatedActionProvider:
    """Process-local state only; never calls the sample app or real infrastructure."""

    def __init__(self) -> None:
        self.services: dict[tuple[UUID, UUID], SimulatedService] = {}
        self.before: dict[UUID, SimulatedService] = {}
        self.results: dict[UUID, dict[str, Any]] = {}
        self.lock = asyncio.Lock()

    def inject(self, org: UUID, service_id: UUID, *, failed: bool = True) -> None:
        self.services[(org, service_id)] = SimulatedService(failed=failed)

    async def observe(self, plan: RemediationPlan) -> RecoverySignals | None:
        state = self.services.get((plan.organization_id, plan.spec.target_service_id))
        if state is None:
            return None
        return RecoverySignals(error_rate=0.5 if state.failed else 0.005,
                               p95_ms=900 if state.failed else 120,
                               cpu_fraction=0.94 if state.failed else 0.4,
                               memory_fraction=0.92 if state.failed else 0.5,
                               healthy=not state.failed, observed_at=datetime.now(UTC))

    async def execute(self, plan: RemediationPlan) -> dict[str, Any]:
        async with self.lock:
            if plan.id in self.results:
                return self.results[plan.id]
            key = (plan.organization_id, plan.spec.target_service_id)
            state = self.services.get(key)
            if state is None:
                raise RuntimeError("Target simulation state is not registered.")
            self.before[plan.id] = state.model_copy(deep=True)
            action = plan.spec.action_type
            params = plan.spec.parameters
            if action in (ActionType.RESTART_MOCK_SERVICE, ActionType.RESET_INJECTED_FAILURE):
                state.failed = False
            elif action == ActionType.RESTORE_KNOWN_GOOD_CONFIGURATION:
                state.configuration_version = params["known_good_version"]
                state.failed = False
            elif action == ActionType.ADJUST_SIMULATED_CAPACITY:
                state.replicas = params["replicas"]
                state.failed = False
            elif action == ActionType.DISABLE_SIMULATED_FAULTY_FEATURE:
                state.disabled_features.add(params["feature"])
                state.failed = False
            result = {"provider": "local_simulation", "action": action.value, "target_service_id": str(plan.spec.target_service_id)}
            self.results[plan.id] = result
            return result

    async def rollback(self, plan: RemediationPlan) -> dict[str, Any]:
        async with self.lock:
            original = self.before.get(plan.id)
            if original is None:
                raise RuntimeError("No completed simulated action can be rolled back.")
            self.services[(plan.organization_id, plan.spec.target_service_id)] = original.model_copy(deep=True)
            return {"provider": "local_simulation", "restored": True}


def recommend_action(hypothesis: RankedHypothesis) -> tuple[ActionType, dict[str, Any], str, str]:
    """Map evidence categories to an allowlisted suggestion; runbooks are citations only."""
    text = hypothesis.description.lower()
    if "database" in text and ("pool" in text or "connection" in text):
        return ActionType.RESTORE_KNOWN_GOOD_CONFIGURATION, {"known_good_version": "v1"}, "Restore known-good simulated database pool settings", "Restore the prior simulated configuration snapshot"
    if "configuration" in text or "deployment" in text:
        return ActionType.RESTORE_KNOWN_GOOD_CONFIGURATION, {"known_good_version": "v1"}, "Restore known-good simulated configuration", "Restore the prior simulated configuration snapshot"
    if "capacity" in text or "resource" in text or "memory" in text:
        return ActionType.ADJUST_SIMULATED_CAPACITY, {"replicas": 2}, "Reduce simulated resource saturation", "Restore the previous simulated replica count"
    if "inventory" in text and ("reservation" in text or "stock" in text):
        return ActionType.RESET_INJECTED_FAILURE, {}, "Clear the simulated inventory conflict", "Restore the prior simulated failure state"
    if "feature" in text:
        return ActionType.DISABLE_SIMULATED_FAULTY_FEATURE, {"feature": "experimental_checkout"}, "Disable the simulated faulty feature", "Restore the previous feature state"
    if "dependency" in text or "payment" in text or "failure" in text:
        return ActionType.RESET_INJECTED_FAILURE, {}, "Clear the simulated injected failure", "Restore the prior simulated failure state"
    return ActionType.RESTART_MOCK_SERVICE, {}, "Restore simulated service health", "Restore the prior simulated service snapshot"


class RemediationCoordinator:
    def __init__(self, repository: PlanRepository, provider: ActionProvider, *, execution_timeout: float = 10, approval_minutes: int = 30, clock: Callable[[], datetime] | None = None) -> None:
        self.repository = repository
        self.provider = provider
        self.execution_timeout = execution_timeout
        self.approval_minutes = approval_minutes
        self.clock = clock or (lambda: datetime.now(UTC))

    async def propose(self, *, org: UUID, incident: UUID, investigation: UUID, service_id: UUID, service_name: str, hypothesis: RankedHypothesis, runbook_chunk_id: str, runbook_source: str, actor: UUID, idempotency_key: str) -> RemediationPlan:
        if not hypothesis.supporting_evidence_ids or hypothesis.status not in ("VERIFIED", "PROVISIONAL"):
            raise ValueError("A cited causal hypothesis is required for remediation planning.")
        action, params, outcome, rollback = recommend_action(hypothesis)
        spec = PlanSpec(action_type=action, target_service_id=service_id, target_service_name=service_name,
                        parameters=params, root_cause_reference=hypothesis.hypothesis_id,
                        runbook_chunk_id=runbook_chunk_id, runbook_source_reference=runbook_source,
                        expected_outcome=outcome, required_permissions=["remediation:approve", "remediation:execute"],
                        risk_level="high" if hypothesis.status != "VERIFIED" else "medium",
                        prerequisites=["Review cited evidence and runbook", "Confirm the target and rollback path"],
                        verification_steps=["Compare error rate, P95 latency and resource usage", "Confirm service health"],
                        rollback_plan=rollback)
        plan = RemediationPlan(id=uuid4(), organization_id=org, incident_id=incident,
                               investigation_id=investigation, idempotency_key=idempotency_key,
                               spec=spec, plan_hash=plan_hash(org, incident, investigation, spec), proposed_by=actor)
        return await self.repository.create(plan, actor)

    async def request_approval(self, org: UUID, plan_id: UUID, actor: UUID) -> RemediationPlan:
        return await self.repository.change(org, plan_id, {PlanStatus.PROPOSED}, {"status": PlanStatus.PENDING_APPROVAL}, actor=actor, kind="approval_requested")

    async def approve(self, org: UUID, plan_id: UUID, actor: UUID, submitted_hash: str) -> RemediationPlan:
        plan = await self._require(org, plan_id)
        self._check_hash(plan, submitted_hash)
        if actor == plan.proposed_by:
            raise ValueError("The proposer cannot approve their own action.")
        now = self.clock()
        return await self.repository.change(org, plan_id, {PlanStatus.PENDING_APPROVAL}, {"status": PlanStatus.APPROVED, "approved_by": actor, "approved_at": now, "approval_expires_at": now + timedelta(minutes=self.approval_minutes)}, actor=actor, kind="approved", detail={"plan_hash": submitted_hash})

    async def reject(self, org: UUID, plan_id: UUID, actor: UUID, reason: str) -> RemediationPlan:
        return await self.repository.change(org, plan_id, {PlanStatus.PENDING_APPROVAL}, {"status": PlanStatus.REJECTED}, actor=actor, kind="rejected", detail={"reason": redact(reason)[:300]})

    async def execute(self, org: UUID, plan_id: UUID, actor: UUID, submitted_hash: str) -> RemediationPlan:
        plan = await self._require(org, plan_id)
        self._check_hash(plan, submitted_hash)
        if plan.status != PlanStatus.APPROVED or plan.approved_by is None or plan.approval_expires_at is None or self.clock() >= plan.approval_expires_at:
            raise ValueError("A current human approval is required before execution.")
        plan = await self.repository.change(org, plan_id, {PlanStatus.APPROVED}, {"status": PlanStatus.EXECUTING, "executed_at": self.clock()}, actor=actor, kind="executing", detail={"plan_hash": submitted_hash})
        try:
            before = await asyncio.wait_for(self.provider.observe(plan), timeout=self.execution_timeout)
            result = await asyncio.wait_for(self.provider.execute(plan), timeout=self.execution_timeout)
            after = await asyncio.wait_for(self.provider.observe(plan), timeout=self.execution_timeout)
            verification = verify_recovery(before, after)
            plan = await self.repository.change(org, plan_id, {PlanStatus.EXECUTING}, {"status": PlanStatus.VERIFICATION, "execution_result": result, "verification": verification}, actor=None, kind="verification_started")
            final = PlanStatus.COMPLETED if verification.status == "recovered" else PlanStatus.FAILED
            return await self.repository.change(org, plan_id, {PlanStatus.VERIFICATION}, {"status": final}, actor=None, kind="recovery_" + verification.status, detail={"reasons": verification.reasons})
        except Exception as exc:
            return await self.repository.change(org, plan_id, {PlanStatus.EXECUTING, PlanStatus.VERIFICATION}, {"status": PlanStatus.FAILED, "execution_result": {"error_type": type(exc).__name__}}, actor=None, kind="execution_failed")

    async def request_rollback(self, org: UUID, plan_id: UUID, actor: UUID) -> RemediationPlan:
        plan = await self._require(org, plan_id)
        self._check_hash(plan, plan.plan_hash)
        if plan.status not in (PlanStatus.COMPLETED, PlanStatus.FAILED) or plan.executed_at is None:
            raise ValueError("Only an executed action can request rollback.")
        now = self.clock()
        return await self.repository.change(org, plan_id, {plan.status}, {"rollback_requested_at": now, "rollback_requested_by": actor, "rollback_approved_by": None, "rollback_approved_at": None, "rollback_approval_expires_at": None, "rollback_hash": rollback_hash(plan, now)}, actor=actor, kind="rollback_requested")

    async def approve_rollback(self, org: UUID, plan_id: UUID, actor: UUID, submitted_hash: str) -> RemediationPlan:
        plan = await self._require(org, plan_id)
        self._check_hash(plan, plan.plan_hash)
        if plan.status not in (PlanStatus.COMPLETED, PlanStatus.FAILED) or plan.rollback_requested_at is None or plan.rollback_hash != submitted_hash or plan.rollback_hash != rollback_hash(plan, plan.rollback_requested_at):
            raise ValueError("Rollback request or hash is invalid.")
        if actor in (plan.proposed_by, plan.rollback_requested_by):
            raise ValueError("The proposer or rollback requester cannot approve their own rollback.")
        now = self.clock()
        return await self.repository.change(org, plan_id, {plan.status}, {"rollback_approved_by": actor, "rollback_approved_at": now, "rollback_approval_expires_at": now + timedelta(minutes=self.approval_minutes)}, actor=actor, kind="rollback_approved", detail={"rollback_hash": submitted_hash})

    async def rollback(self, org: UUID, plan_id: UUID, actor: UUID, submitted_hash: str) -> RemediationPlan:
        plan = await self._require(org, plan_id)
        self._check_hash(plan, plan.plan_hash)
        if plan.status not in (PlanStatus.COMPLETED, PlanStatus.FAILED) or plan.rollback_requested_at is None or plan.rollback_hash != submitted_hash or plan.rollback_hash != rollback_hash(plan, plan.rollback_requested_at) or plan.rollback_approved_by is None or plan.rollback_approval_expires_at is None or self.clock() >= plan.rollback_approval_expires_at:
            raise ValueError("A current human rollback approval is required.")
        # Claim the one-time rollback before any provider call.
        plan = await self.repository.change(org, plan_id, {plan.status}, {"status": PlanStatus.EXECUTING, "rollback_approval_expires_at": None}, actor=actor, kind="rollback_executing")
        try:
            result = await asyncio.wait_for(self.provider.rollback(plan), timeout=self.execution_timeout)
            return await self.repository.change(org, plan_id, {PlanStatus.EXECUTING}, {"status": PlanStatus.ROLLED_BACK, "execution_result": {**(plan.execution_result or {}), "rollback": result}}, actor=None, kind="rolled_back")
        except Exception as exc:
            return await self.repository.change(org, plan_id, {PlanStatus.EXECUTING}, {"status": PlanStatus.FAILED, "execution_result": {**(plan.execution_result or {}), "rollback_error_type": type(exc).__name__}}, actor=None, kind="rollback_failed")

    async def _require(self, org: UUID, plan_id: UUID) -> RemediationPlan:
        plan = await self.repository.get(org, plan_id)
        if plan is None:
            raise LookupError("Remediation plan was not found.")
        return plan

    @staticmethod
    def _check_hash(plan: RemediationPlan, submitted_hash: str) -> None:
        from secrets import compare_digest
        expected = plan_hash(plan.organization_id, plan.incident_id, plan.investigation_id, plan.spec)
        if not compare_digest(plan.plan_hash, expected) or not compare_digest(plan.plan_hash, submitted_hash):
            raise ValueError("Remediation plan hash does not match its approved content.")
