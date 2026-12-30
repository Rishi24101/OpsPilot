"""Correlated synthetic incidents backed by the real RCA and remediation engines."""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from app.repositories.knowledge import InMemoryKnowledgeStore
from app.services.investigations import Evidence, Fact, Hypothesis, RCAReport
from app.services.knowledge_base import KnowledgeDocument, KnowledgeService, chunk_markdown
from app.services.model_provider import EmbeddingResult, MockModelProvider, Usage, redact
from app.services.rca_engine import RCAAnalysis, rank_investigation
from app.services.remediation import (
    InMemoryPlanRepository,
    RemediationCoordinator,
    SimulatedActionProvider,
)

ORG = uuid5(NAMESPACE_URL, "opspilot.demo.organization")
SERVICES = {
    name: uuid5(NAMESPACE_URL, f"opspilot.demo.service.{name}")
    for name in ("order", "payment", "inventory", "user")
}
DEPENDENCIES = [("order", "payment"), ("order", "inventory"), ("order", "user")]


class DemoEmbeddingProvider(MockModelProvider):
    """Deterministic local token vectors; no model or network calls."""

    def __init__(self) -> None:
        super().__init__(dimensions=64)

    def embed(self, text: str, *, organization_id: UUID) -> EmbeddingResult:
        vector = [0.0] * self.dimensions
        for token in re.findall(r"[a-z0-9]+", redact(text).lower()):
            slot = int.from_bytes(hashlib.sha256(token.encode()).digest()[:4], "big") % self.dimensions
            vector[slot] += 1
        length = math.sqrt(sum(value * value for value in vector))
        if length:
            vector = [value / length for value in vector]
        return EmbeddingResult(vector, "demo-token-hash", Usage(0, 0, 0))


@dataclass(frozen=True)
class Scenario:
    key: str
    title: str
    service: str
    cause: str
    error_type: str
    severity: str
    error_rate: float
    p95_ms: int
    cpu: float
    memory: float
    runbook: str


SCENARIOS = {
    row.key: row for row in (
        Scenario("database_connections", "Database connection exhaustion", "order", "Database connection pool saturation", "DatabaseConnectionError", "P1", .52, 1250, .72, .77, "Check pool utilization, release leaked connections, and restore a known-good configuration."),
        Scenario("memory_saturation", "Memory saturation", "inventory", "Resource saturation or memory pressure", "OutOfMemoryError", "P1", .39, 980, .96, .98, "Confirm heap pressure and adjust simulated capacity after human approval."),
        Scenario("payment_failure", "Payment authorization failures", "payment", "Payment authorization failure", "PaymentGatewayError", "P1", .61, 1100, .64, .67, "Inspect gateway errors and reset the injected payment failure after approval."),
        Scenario("inventory_failure", "Inventory reservation inconsistencies", "inventory", "Inventory reservation inconsistency", "InventoryConflict", "P2", .32, 710, .65, .72, "Compare reservation and stock records, then reset the injected failure."),
        Scenario("latency_spike", "API latency spike", "order", "Upstream dependency timeout", "DeadlineExceeded", "P2", .18, 1800, .82, .74, "Inspect slow traces and dependency latency; restore simulated service health."),
        Scenario("cascading_failure", "Cascading checkout failures", "order", "Upstream dependency failure", "DependencyUnavailable", "P1", .68, 2100, .87, .83, "Inspect downstream payment and inventory paths before resetting the injected failure."),
        Scenario("faulty_deployment", "Faulty deployment", "user", "Recent deployment or configuration regression", "ConfigurationError", "P2", .43, 870, .71, .70, "Verify the deployment marker and restore the known-good configuration."),
        Scenario("dependency_timeout", "Dependency timeout", "order", "Upstream dependency timeout", "GatewayTimeout", "P2", .31, 1600, .76, .69, "Check dependency timeout spans and reset the injected timeout."),
    )
}


def iso(value: datetime) -> str:
    return value.isoformat()


class DemoRuntime:
    """One instance per app process; never used outside explicit APP_ENV=demo."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.sessions: dict[str, tuple[dict, datetime]] = {}
        self.refresh_tokens: dict[str, tuple[dict, datetime]] = {}
        self.incidents: dict[str, dict] = {}
        self.scenario_by_incident: dict[str, Scenario] = {}
        self.inject_keys: dict[str, tuple[str, str]] = {}
        self.events: dict[str, list[dict]] = {}
        self.runs: dict[str, dict] = {}
        self.rcas: dict[str, RCAAnalysis] = {}
        self.telemetry: dict[str, dict] = {}
        self.documents: dict[str, dict] = {}
        self.knowledge = KnowledgeService(InMemoryKnowledgeStore(), DemoEmbeddingProvider(), dimensions=64)
        self.plan_repo = InMemoryPlanRepository()
        self.provider = SimulatedActionProvider()
        self.coordinator = RemediationCoordinator(self.plan_repo, self.provider)
        self._seed_documents()

    def _seed_documents(self) -> None:
        now = iso(datetime.now(UTC))
        for scenario in SCENARIOS.values():
            self.documents[scenario.key] = {
                "document_id": scenario.key, "version": "1", "title": f"{scenario.title} runbook",
                "file_path": f"runbooks/{scenario.key}.md", "doc_type": "runbook",
                "service_names": [scenario.service], "environment": "demo", "incident_category": scenario.key,
                "content_hash": hashlib.sha256(scenario.runbook.encode()).hexdigest(),
                "status": "indexed", "chunk_count": 1, "created_at": now, "indexed_at": now,
                "error": None, "content": scenario.runbook,
            }
            self.index_document(scenario.key)

    def index_document(self, document_id: str) -> None:
        row = self.documents[document_id]
        source = KnowledgeDocument(
            organization_id=ORG, document_id=document_id, title=row["title"],
            file_path=row["file_path"], doc_type=row["doc_type"],
            service_names=tuple(row["service_names"]), version=row["version"],
            markdown=f"# {row['title']}\n{row['title']}. {row['content']}",
            environment=row["environment"], incident_category=row["incident_category"],
            indexed_at=row["indexed_at"] or "",
        )
        chunks = chunk_markdown(source, max_words=512, overlap=64)
        row["chunk_count"] = len(chunks)
        self.knowledge.store.replace_document(ORG, document_id, [
            (chunk, self.knowledge.model.embed(chunk.content, organization_id=ORG).vector) for chunk in chunks
        ])

    def login(self, email: str, role: str) -> dict:
        if role not in {"VIEWER", "OPERATOR", "SRE_LEAD", "ADMIN"}:
            raise ValueError("Unknown demo role.")
        user = {"id": str(uuid5(NAMESPACE_URL, f"opspilot.demo.user.{role}")),
                "organization_id": str(ORG), "full_name": f"Demo {role.replace('_', ' ').title()}",
                "email": email, "role": role, "is_active": True}
        return self._issue(user)

    def _issue(self, user: dict) -> dict:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        self.sessions[access] = (user, now + timedelta(minutes=15))
        self.refresh_tokens[refresh] = (user, now + timedelta(hours=8))
        return {"access_token": access, "refresh_token": refresh, "expires_in": 900, "user": user}

    def refresh(self, token: str) -> dict:
        row = self.refresh_tokens.pop(token, None)
        if row is None or row[1] < datetime.now(UTC):
            raise LookupError("Demo session expired.")
        return self._issue(row[0])

    def user(self, token: str) -> dict:
        row = self.sessions.get(token)
        if row is None or row[1] < datetime.now(UTC):
            raise LookupError("Demo session expired.")
        return row[0]

    def emit(self, incident_id: str, kind: str, detail: dict, at: datetime, correlation_id: str) -> None:
        self.events.setdefault(incident_id, []).append({
            "kind": kind, "detail": {**detail, "correlation_id": correlation_id}, "at": iso(at),
        })

    async def inject(self, key: str, idempotency_key: str, correlation_id: str, *, omit_traces: bool = False,
                     provider_outage: bool = False) -> dict:
        scenario = SCENARIOS[key]
        async with self.lock:
            existing = self.inject_keys.get(idempotency_key)
            if existing:
                if existing[0] != key:
                    raise ValueError("Idempotency key was reused for a different scenario.")
                return self.incidents[existing[1]]
            now = datetime.now(UTC)
            incident_id = str(uuid4())
            service_id = str(SERVICES[scenario.service])
            trace_id = uuid4().hex
            incident = {
                "id": incident_id, "service_id": service_id, "title": scenario.title,
                "description": f"Synthetic {scenario.cause.lower()} on {scenario.service}; correlation {correlation_id}.",
                "severity": scenario.severity, "status": "DETECTED", "assigned_user_id": None,
                "first_observed_at": iso(now), "last_observed_at": iso(now), "resolved_at": None,
                "resolution_summary": None, "version": 1,
            }
            self.incidents[incident_id] = incident
            self.scenario_by_incident[incident_id] = scenario
            self.inject_keys[idempotency_key] = (key, incident_id)
            self.telemetry[incident_id] = {
                "trace_id": trace_id, "omit_traces": omit_traces, "provider_outage": provider_outage,
                "logs": [{"timestamp": iso(now - timedelta(seconds=30 - i * 10)), "severity": "ERROR",
                          "service": scenario.service, "environment": "demo", "request_id": correlation_id,
                          "trace_id": trace_id, "route": "/checkout", "operation": scenario.cause,
                          "status_code": 500, "error_type": scenario.error_type,
                          "duration_ms": scenario.p95_ms} for i in range(3)],
            }
            self.provider.inject(ORG, SERVICES[scenario.service])
            self.emit(incident_id, "failure_injected", {"scenario": key}, now, correlation_id)
            self.emit(incident_id, "telemetry_observed", {"log_count": 3, "trace_id": trace_id}, now, correlation_id)
            self.emit(incident_id, "anomaly_detected", {"error_rate": scenario.error_rate, "p95_ms": scenario.p95_ms}, now, correlation_id)
            self.emit(incident_id, "incident_created", {"severity": scenario.severity}, now, correlation_id)
            return incident

    def evidence(self, incident_id: str) -> list[Evidence]:
        scenario = self.scenario_by_incident[incident_id]
        at = datetime.fromisoformat(self.incidents[incident_id]["first_observed_at"])
        evidence = [
            Evidence(evidence_id=f"{incident_id}:log", source="LOKI", summary=f"{scenario.error_type}: {scenario.cause} in {scenario.service}", observed_at=at, confidence=.91),
            Evidence(evidence_id=f"{incident_id}:metric", source="PROMETHEUS", summary=f"{scenario.cause}; error rate {scenario.error_rate:.0%}, P95 {scenario.p95_ms} ms", observed_at=at, confidence=.93),
            Evidence(evidence_id=f"{incident_id}:anomaly", source="ANOMALY", summary=f"{scenario.cause} anomaly crossed deterministic thresholds", observed_at=at, confidence=.85),
        ]
        if not self.telemetry[incident_id]["omit_traces"]:
            evidence.append(Evidence(evidence_id=f"{incident_id}:trace", source="TEMPO", summary=f"Failed {scenario.service} span: {scenario.cause}", observed_at=at, confidence=.88))
        if scenario.key == "faulty_deployment":
            evidence.append(Evidence(evidence_id=f"{incident_id}:deployment", source="DEPLOYMENT", summary="Deployment version v2 preceded configuration failure", observed_at=at - timedelta(minutes=2), confidence=.9))
        return evidence

    async def search(self, query: str, *, service_name: str | None = None, limit: int = 8) -> dict:
        hits = await self.knowledge.search_hybrid(ORG, query, service_name=service_name, limit=limit)
        results = [{"document_id": hit.chunk.document_id, "chunk_id": hit.chunk.chunk_id,
                    "file_path": hit.chunk.file_path, "header_path": hit.chunk.header_path,
                    "doc_type": hit.chunk.doc_type, "service_names": list(hit.chunk.service_names),
                    "version": hit.chunk.version,
                    "source_reference": f"{hit.chunk.file_path}#{hit.chunk.header_path}",
                    "content": hit.chunk.content, "relevance_score": hit.similarity_score} for hit in hits]
        return {"results": results, "context": self.knowledge.assemble_context(hits)[:8000]}

    async def investigate(self, incident_id: str, correlation_id: str) -> dict:
        incident = self.incidents[incident_id]
        old = [row for row in self.runs.values() if row["incident_id"] == incident_id and row["status"] in ("complete", "inconclusive")]
        if old:
            return old[-1]
        now = datetime.now(UTC)
        run_id = str(uuid4())
        evidence = self.evidence(incident_id)
        scenario = self.scenario_by_incident[incident_id]
        knowledge = await self.search(scenario.cause, service_name=scenario.service)
        if not knowledge["results"]:
            knowledge = await self.search(scenario.service, service_name=scenario.service)
        outage = self.telemetry[incident_id]["provider_outage"]
        citations = [item["source_reference"] for item in knowledge["results"][:2]]
        report = RCAReport(
            status="INCONCLUSIVE" if outage else "PROVISIONAL",
            observed_facts=[Fact(description=item.summary, evidence_ids=[item.evidence_id]) for item in evidence],
            hypotheses=[] if outage else [Hypothesis(description=scenario.cause,
                supporting_evidence_ids=[item.evidence_id for item in evidence], confidence=.85)],
            knowledge_citations=citations,
            reason="Mock model provider unavailable; telemetry evidence remains available." if outage else "Evidence supports a provisional causal hypothesis.",
        )
        analysis = rank_investigation(incident_id=UUID(incident_id), investigation_id=UUID(run_id),
            primary_service=scenario.service, incident_at=datetime.fromisoformat(incident["first_observed_at"]),
            evidence=evidence, report=report, findings=[{"agent": "log_analysis", "summary": evidence[0].summary}],
            edges=DEPENDENCIES)
        self.rcas[incident_id] = analysis
        activity = [{"timestamp": iso(now), "agent": agent, "action": action, "summary": summary}
                    for agent, action, summary in (("supervisor", "plan", "Selected telemetry and knowledge agents"),
                        ("log_analysis", "analyze", evidence[0].summary),
                        ("metrics_analysis", "analyze", evidence[1].summary),
                        ("knowledge_retrieval", "retrieve", f"Found {len(citations)} cited runbooks"),
                        ("verification", "complete", report.reason or "Evidence reviewed"))]
        run = {"run_id": run_id, "incident_id": incident_id, "status": "inconclusive" if outage else "complete",
               "report": report.model_dump(mode="json"), "evidence_count": len(evidence), "finding_count": 1,
               "knowledge_count": len(citations), "audit_timeline": activity,
               "error_summary": "Mock model provider unavailable" if outage else None,
               "created_at": iso(now), "completed_at": iso(now),
               "evidence": [item.model_dump(mode="json") for item in evidence],
               "findings": [{"agent": "log_analysis", "summary": evidence[0].summary}],
               "knowledge_references": [{"source_reference": item} for item in citations]}
        self.runs[run_id] = run
        incident["status"] = "INVESTIGATING"
        incident["version"] += 1
        self.emit(incident_id, "investigation_completed", {"run_id": run_id, "status": run["status"]}, now, correlation_id)
        return run

    def service_view(self, name: str) -> dict:
        failed = any(row["service_id"] == str(SERVICES[name]) and row["status"] not in ("RESOLVED", "CLOSED") for row in self.incidents.values())
        return {"id": str(SERVICES[name]), "name": name, "environment": "demo", "description": f"Fictional {name} service",
                "criticality": "HIGH" if name in ("order", "payment") else "MEDIUM", "owner": "Demo operations",
                "health": "degraded" if failed else "healthy", "deployment_version": "v2" if name == "user" and failed else "v1",
                "active": True}

    def after_execution(self, incident_id: str, correlation_id: str, recovered: bool) -> None:
        at = datetime.now(UTC)
        incident = self.incidents[incident_id]
        if recovered:
            incident.update(status="RESOLVED", resolved_at=iso(at), last_observed_at=iso(at),
                            resolution_summary="Simulated recovery verified against post-action signals.")
        else:
            incident["status"] = "VERIFYING"
        incident["version"] += 1
        self.emit(incident_id, "recovery_verified" if recovered else "recovery_inconclusive", {"recovered": recovered}, at, correlation_id)
