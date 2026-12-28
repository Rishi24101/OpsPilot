"""Offline LangGraph fan-out, causal validation, and Redis checkpoint tests."""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import fakeredis
import pytest

from app.repositories.investigation_checkpoint import RedisCheckpointSaver
from app.repositories.knowledge import InMemoryKnowledgeStore
from app.schemas.telemetry import TimeWindow
from app.services.investigations import (
    Evidence,
    InvestigationState,
    InvestigationWorkflow,
    build_rca_prompt,
    safe_report,
)
from app.services.knowledge_base import KnowledgeService
from app.services.model_provider import EmbeddingResult, ModelResult, Usage


class FixtureModel:
    def __init__(self, response: str | None = None) -> None:
        self.response = response
        self.prompts: list[str] = []

    def embed(self, text: str, *, organization_id: UUID) -> EmbeddingResult:
        return EmbeddingResult([1.0] * 8, "fixture", Usage(0, 0, 0))

    def generate(
        self, prompt: str, *, complex_case: bool = False, tool_calls: int = 0
    ) -> ModelResult:
        self.prompts.append(prompt)
        response = self.response or json.dumps(
            {
                "status": "VERIFIED",
                "observed_facts": [{"description": "Errors increased", "evidence_ids": ["L1"]}],
                "correlations": [
                    {"description": "Errors followed pool saturation", "evidence_ids": ["L1", "M1"]}
                ],
                "hypotheses": [
                    {
                        "description": "Pool starvation",
                        "supporting_evidence_ids": ["L1", "M1"],
                        "contradicting_evidence_ids": [],
                        "confidence": 0.95,
                    }
                ],
                "root_cause": "Database connection pool starvation",
                "knowledge_citations": [],
            }
        )
        return ModelResult(response, "fixture", Usage(0, 0, 0))


class FixtureTools:
    def __init__(self, *, empty: bool = False) -> None:
        self.empty = empty
        self.calls: list[str] = []

    async def _result(self, name: str, evidence_id: str, source: str) -> list[Evidence]:
        self.calls.append(name)
        await asyncio.sleep(0.01)
        if self.empty:
            return []
        return [
            Evidence(
                evidence_id=evidence_id,
                source=source,
                summary=f"{name} observed pool pressure",
                observed_at=datetime.now(UTC),
                confidence=0.9,
            )
        ]

    async def logs(self, scope: InvestigationState, window: TimeWindow) -> list[Evidence]:
        return await self._result("logs", "L1", "LOKI")

    async def metrics(self, scope: InvestigationState, window: TimeWindow) -> list[Evidence]:
        return await self._result("metrics", "M1", "PROMETHEUS")

    async def traces(self, scope: InvestigationState, window: TimeWindow) -> list[Evidence]:
        return await self._result("traces", "T1", "TEMPO")

    async def deployments(self, scope: InvestigationState, window: TimeWindow) -> list[Evidence]:
        return await self._result("deployments", "D1", "DEPLOYMENT")


def initial() -> InvestigationState:
    return {
        "organization_id": str(uuid4()),
        "incident_id": str(uuid4()),
        "run_id": str(uuid4()),
        "service_id": str(uuid4()),
        "service_name": "order",
        "blast_radius": ["payment"],
        "title": "Database pool starvation",
        "description": "Order requests failed",
        "severity": "P2",
        "observed_at": datetime.now(UTC).isoformat(),
        "cycle": 0,
        "evidence": [],
        "audit": [],
        "errors": [],
    }


@pytest.mark.asyncio
async def test_parallel_graph_produces_verified_rca_and_redis_checkpoint() -> None:
    state = initial()
    model = FixtureModel()
    tools = FixtureTools()
    knowledge = KnowledgeService(InMemoryKnowledgeStore(), model, dimensions=8)
    saver = RedisCheckpointSaver(fakeredis.FakeRedis())
    workflow = InvestigationWorkflow(tools, knowledge, model, checkpointer=saver)
    result = await workflow.run(state)
    assert result["report"]["status"] == "VERIFIED"
    assert result["cycle"] == 1
    assert set(tools.calls) == {"logs", "metrics", "traces", "deployments"}
    assert [step["agent"] for step in result["audit"]].index("sync_telemetry") > max(
        [step["agent"] for step in result["audit"]].index(name)
        for name in ("logs", "metrics", "traces")
    )
    config = {
        "configurable": {
            "thread_id": f"{state['organization_id']}:{state['incident_id']}:{state['run_id']}"
        }
    }
    saved = saver.get_tuple(config)
    assert saved is not None
    assert saved.checkpoint["channel_values"]["report"]["status"] == "VERIFIED"
    assert len(list(saver.list(config, limit=2))) == 2
    assert saved.parent_config is not None
    assert "chain_of_thought" not in json.dumps(result["audit"])


@pytest.mark.asyncio
async def test_supervisor_selects_relevant_agents_and_records_state() -> None:
    state = initial()
    state["severity"] = "P3"
    tools = FixtureTools()
    model = FixtureModel()
    workflow = InvestigationWorkflow(tools, KnowledgeService(InMemoryKnowledgeStore(), model, dimensions=8), model, checkpointer=RedisCheckpointSaver(fakeredis.FakeRedis()))
    result = await workflow.run(state)
    assert result["selected_agents"] == ["logs", "metrics"]
    assert set(tools.calls) == {"logs", "metrics"}
    assert result["investigation_id"] == state["run_id"]
    assert result["affected_services"] == ["order", "payment"]
    assert result["agent_findings"]
    assert result["investigation_status"] == "complete"


@pytest.mark.asyncio
async def test_knowledge_agent_keeps_citations_and_verifier_rejects_measurements() -> None:
    state = initial()
    model = FixtureModel(json.dumps({
        "status": "VERIFIED",
        "observed_facts": [{"description": "CPU reached 99%", "evidence_ids": ["M1"]}],
        "hypotheses": [{"description": "Pool starvation", "supporting_evidence_ids": ["L1", "M1"], "confidence": 0.95}],
        "root_cause": "Database connection pool starvation",
        "knowledge_citations": [],
    }))
    knowledge = KnowledgeService(InMemoryKnowledgeStore(), model, dimensions=8)
    await knowledge.ingest_file(UUID(state["organization_id"]), "pool", "pool.md", b"# Recovery\nDatabase pool starvation rollback guidance.", title="Pool", doc_type="runbook", service_names=("order",))
    workflow = InvestigationWorkflow(FixtureTools(), knowledge, model, checkpointer=RedisCheckpointSaver(fakeredis.FakeRedis()))
    result = await workflow.run(state)
    assert result["retrieved_knowledge"][0]["document_id"] == "pool"
    assert result["report"]["status"] == "PROVISIONAL"
    assert result["report"]["observed_facts"] == []
    assert result["root_cause_hypotheses"]
    assert result["llm_usage"]["estimated_usd"] == 0


@pytest.mark.asyncio
async def test_cancel_endpoint_persists_status_and_emits_terminal_event(monkeypatch: pytest.MonkeyPatch) -> None:
    from fakeredis.aioredis import FakeRedis

    from app.api.v1.endpoints import investigations as endpoint

    tenant, incident_id, run_id = uuid4(), uuid4(), uuid4()
    row = SimpleNamespace(id=run_id, status="running", completed_at=None, error_summary=None)
    redis = FakeRedis()

    class Context:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *args: object) -> None:
            return None

    class Session:
        def begin(self) -> Context:
            return Context()

        async def scalar(self, statement: Any) -> Any:
            return row

    async def tenant_context(session: Any, organization_id: UUID) -> None:
        assert organization_id == tenant

    monkeypatch.setattr(endpoint, "set_tenant_context", tenant_context)
    monkeypatch.setattr(endpoint, "get_redis_client", lambda: redis)
    user = SimpleNamespace(organization_id=tenant)
    result = await endpoint.cancel_investigation(incident_id, run_id, user, Session())
    assert result["status"] == "cancelled" and row.completed_at is not None
    stream = await redis.xrange(endpoint.stream_key(tenant, run_id))
    assert json.loads(stream[0][1][b"event"])["action"] == "CANCELLED"
    await redis.aclose()


@pytest.mark.asyncio
async def test_investigation_list_and_evidence_are_tenant_scoped(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api.v1.endpoints import investigations as endpoint

    tenant, incident_id, run_id = uuid4(), uuid4(), uuid4()
    row = SimpleNamespace(id=run_id, status="running", created_at=datetime.now(UTC), completed_at=None, evidence=[{"evidence_id": "L1"}], findings=[{"agent": "logs"}], knowledge_refs=[{"document_id": "pool"}])

    class Context:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *args: object) -> None:
            return None

    class ListSession:
        def begin(self) -> Context:
            return Context()

        async def scalar(self, statement: Any) -> Any:
            return incident_id

        async def scalars(self, statement: Any) -> Any:
            return [row]

    class DetailSession(ListSession):
        async def scalar(self, statement: Any) -> Any:
            return row

    async def tenant_context(session: Any, organization_id: UUID) -> None:
        assert organization_id == tenant

    monkeypatch.setattr(endpoint, "set_tenant_context", tenant_context)
    user = SimpleNamespace(organization_id=tenant)
    listed = await endpoint.list_investigations(incident_id, user, ListSession(), 50)
    evidence = await endpoint.get_investigation_evidence(incident_id, run_id, user, DetailSession())
    assert listed[0]["run_id"] == str(run_id)
    assert evidence["evidence"][0]["evidence_id"] == "L1"
    assert evidence["knowledge_references"][0]["document_id"] == "pool"


@pytest.mark.asyncio
async def test_inconclusive_retries_are_bounded_and_cannot_invent_evidence() -> None:
    model = FixtureModel()
    tools = FixtureTools(empty=True)
    workflow = InvestigationWorkflow(
        tools,
        KnowledgeService(InMemoryKnowledgeStore(), model, dimensions=8),
        model,
        checkpointer=RedisCheckpointSaver(fakeredis.FakeRedis()),
    )
    result = await workflow.run(initial())
    assert result["cycle"] == 3
    assert result["report"]["status"] == "INCONCLUSIVE"
    assert len(tools.calls) == 12
    assert model.prompts == []


@pytest.mark.asyncio
async def test_partial_tool_failure_and_malformed_model_end_inconclusive() -> None:
    class SlowLogs(FixtureTools):
        async def logs(self, scope: InvestigationState, window: TimeWindow) -> list[Evidence]:
            await asyncio.sleep(0.03)
            return await super().logs(scope, window)

    model = FixtureModel("{malformed")
    workflow = InvestigationWorkflow(SlowLogs(), KnowledgeService(InMemoryKnowledgeStore(), model, dimensions=8), model, checkpointer=RedisCheckpointSaver(fakeredis.FakeRedis()), tool_timeout_seconds=0.025)
    result = await workflow.run(initial())
    assert result["cycle"] == 3
    assert result["report"]["status"] == "INCONCLUSIVE"
    assert "logs_unavailable" in result["errors"]
    assert "rca_unavailable" in result["errors"]


def test_rca_downgrades_uncorroborated_verification() -> None:
    raw = json.dumps(
        {
            "status": "VERIFIED",
            "observed_facts": [{"description": "Error", "evidence_ids": ["L1"]}],
            "hypotheses": [
                {
                    "description": "Cause",
                    "supporting_evidence_ids": ["L1"],
                    "confidence": 0.99,
                }
            ],
            "root_cause": "Unproven cause",
        }
    )
    evidence = [
        Evidence(
            evidence_id="L1",
            source="LOKI",
            summary="Error",
            observed_at=datetime.now(UTC),
            confidence=0.8,
        )
    ]
    report = safe_report(raw, evidence, set())
    assert report.status == "PROVISIONAL"
    with pytest.raises(ValueError, match="unknown evidence"):
        safe_report(raw.replace('"L1"', '"FAKE"'), evidence, set())


def test_anomaly_and_prometheus_are_one_correlated_source() -> None:
    evidence = [
        Evidence(evidence_id="M1", source="PROMETHEUS", summary="Error rate rose", observed_at=datetime.now(UTC), confidence=0.9),
        Evidence(evidence_id="A1", source="ANOMALY", summary="Error rate anomaly", observed_at=datetime.now(UTC), confidence=0.8),
    ]
    report = safe_report(json.dumps({"status": "VERIFIED", "hypotheses": [{"description": "Error rate surge", "supporting_evidence_ids": ["M1", "A1"], "confidence": 0.95}], "root_cause": "Error rate surge"}), evidence, set())
    assert report.status == "PROVISIONAL"


def test_rca_prompt_respects_input_budget() -> None:
    evidence = [
        Evidence(
            evidence_id=f"E{index}",
            source="LOKI",
            summary="Connection pool starvation " * 12,
            observed_at=datetime.now(UTC),
            confidence=0.8,
        )
        for index in range(30)
    ]
    prompt, included, citations = build_rca_prompt(
        "Pool incident",
        evidence,
        "[KNOWLEDGE CITATION] " + "runbook " * 1000,
        {"missing-citation"},
        budget_bytes=4096,
    )
    assert len(prompt.encode("utf-8")) <= 4096
    assert 0 < len(included) < len(evidence)
    assert citations == set()


@pytest.mark.asyncio
async def test_sse_only_emits_allowlisted_redacted_audit_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fakeredis.aioredis import FakeRedis

    from app.api.v1.endpoints import investigations as endpoint

    tenant, incident_id, run_id = uuid4(), uuid4(), uuid4()
    redis = FakeRedis()
    await redis.xadd(
        endpoint.stream_key(tenant, run_id),
        {
            "event": json.dumps(
                {
                    "timestamp": datetime.now(UTC).isoformat(),
                    "agent": "workflow",
                    "action": "COMPLETE",
                    "summary": "password=secret123",
                    "private_reasoning": "must never stream",
                }
            )
        },
    )

    async def identity(ticket: str, incident: UUID) -> Any:
        assert incident == incident_id
        return SimpleNamespace(organization_id=tenant)

    async def tenant_context(session: Any, org: UUID) -> None:
        assert org == tenant

    class Context:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *args: object) -> None:
            return None

    class Session:
        def begin(self) -> Context:
            return Context()

        async def scalar(self, statement: Any) -> Any:
            return SimpleNamespace(id=run_id)

    class Request:
        async def is_disconnected(self) -> bool:
            return False

    monkeypatch.setattr(endpoint, "consume_streaming_ticket", identity)
    monkeypatch.setattr(endpoint, "set_tenant_context", tenant_context)
    monkeypatch.setattr(endpoint, "get_redis_client", lambda: redis)
    response = await endpoint.stream_investigation(
        incident_id, run_id, Request(), Session(), "ticket-12345"
    )
    chunks = [chunk async for chunk in response.body_iterator]
    body = "".join(chunks)
    assert "event: complete" in body
    assert "private_reasoning" not in body
    assert "secret123" not in body
    await redis.aclose()


@pytest.mark.parametrize("empty,expected", [(False, "complete"), (True, "inconclusive")])
def test_worker_persists_report_with_injected_infrastructure(
    monkeypatch: pytest.MonkeyPatch,
    empty: bool,
    expected: str,
) -> None:
    from app.models.incident import Incident, IncidentNotification
    from app.models.investigation import InvestigationRun
    from app.models.telemetry import TelemetryService
    from app.workers import tasks_investigation as worker

    tenant, incident_id, service_id, run_id = uuid4(), uuid4(), uuid4(), uuid4()
    run = InvestigationRun(
        id=run_id,
        organization_id=tenant,
        incident_id=incident_id,
        status="queued",
        audit_timeline=[],
    )
    incident = Incident(
        id=incident_id,
        organization_id=tenant,
        service_id=service_id,
        title="Pool starvation",
        description="Errors",
        severity="P2",
        last_observed_at=datetime.now(UTC),
    )
    service = TelemetryService(
        id=service_id, organization_id=tenant, name="order", environment="development"
    )

    class Rows:
        def all(self) -> list[Any]:
            return []

    notifications: list[IncidentNotification] = []

    class Session:
        def scalar(self, statement: Any) -> Any:
            entity = statement.column_descriptions[0]["entity"]
            return {InvestigationRun: run, Incident: incident, TelemetryService: service}[entity]

        def scalars(self, statement: Any) -> Rows:
            return Rows()

        def add(self, row: IncidentNotification) -> None:
            notifications.append(row)

    @contextmanager
    def db_session(*, organization_id: UUID):
        assert organization_id == tenant
        yield Session()

    model = FixtureModel()
    knowledge = KnowledgeService(InMemoryKnowledgeStore(), model, dimensions=8)
    redis = fakeredis.FakeRedis()
    monkeypatch.setattr(worker, "get_worker_db_session", db_session)
    monkeypatch.setattr(worker, "get_knowledge_service", lambda: knowledge)
    monkeypatch.setattr(worker, "ProductionInvestigationTools", lambda: FixtureTools(empty=empty))
    monkeypatch.setattr(worker, "Redis", SimpleNamespace(from_url=lambda _: redis))
    assert worker.run_investigation.run(str(tenant), str(incident_id), str(run_id)) == expected
    assert run.status == expected
    assert run.report is not None and run.report["status"] == (
        "INCONCLUSIVE" if empty else "VERIFIED"
    )
    assert run.audit_timeline
    assert len(notifications) == int(empty)


def test_worker_stops_when_persisted_run_is_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.models.incident import Incident
    from app.models.investigation import InvestigationRun
    from app.models.telemetry import TelemetryService
    from app.workers import tasks_investigation as worker

    tenant, incident_id, service_id, run_id = uuid4(), uuid4(), uuid4(), uuid4()
    run = InvestigationRun(id=run_id, organization_id=tenant, incident_id=incident_id, status="queued", audit_timeline=[], evidence=[], findings=[], knowledge_refs=[], usage={})
    incident = Incident(id=incident_id, organization_id=tenant, service_id=service_id, title="Pool failure", description="Errors", severity="P2", last_observed_at=datetime.now(UTC))
    service = TelemetryService(id=service_id, organization_id=tenant, name="order", environment="development")

    class Session:
        def scalar(self, statement: Any) -> Any:
            entity = statement.column_descriptions[0]["entity"]
            return {InvestigationRun: run, Incident: incident, TelemetryService: service}[entity]

        def scalars(self, statement: Any) -> Any:
            return SimpleNamespace(all=lambda: [])

    @contextmanager
    def db_session(*, organization_id: UUID) -> Any:
        assert organization_id == tenant
        yield Session()

    class CancelWorkflow:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def run(self, initial: Any, on_audit: Any, on_progress: Any) -> Any:
            await on_progress({"audit": []})
            run.status = "cancelled"
            await on_progress({"audit": []})
            raise AssertionError("Cancellation must stop the graph.")

    model = FixtureModel()
    monkeypatch.setattr(worker, "get_worker_db_session", db_session)
    monkeypatch.setattr(worker, "get_knowledge_service", lambda: SimpleNamespace(model=model))
    monkeypatch.setattr(worker, "InvestigationWorkflow", CancelWorkflow)
    monkeypatch.setattr(worker, "ProductionInvestigationTools", lambda: FixtureTools())
    monkeypatch.setattr(worker, "Redis", SimpleNamespace(from_url=lambda _: fakeredis.FakeRedis()))
    assert worker.run_investigation.run(str(tenant), str(incident_id), str(run_id)) == "cancelled"
    assert run.status == "cancelled"


@pytest.mark.asyncio
async def test_production_tools_summarize_tenant_scoped_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import asynccontextmanager

    from app.models.anomaly import AnomalyEvent
    from app.services import investigation_tools as tools_module

    scope = initial()
    now = datetime.now(UTC)

    class Store:
        async def logs(self, service: Any, window: Any, **kwargs: Any) -> list[Any]:
            assert str(service.organization_id) == scope["organization_id"]
            return [
                SimpleNamespace(
                    error_type="PoolExhausted",
                    route="/orders",
                    deployment_version="v2",
                    timestamp=now,
                    request_id="request-1",
                )
            ]

        async def metrics(self, service: Any, metric: Any, window: Any) -> Any:
            sample = SimpleNamespace(timestamp=now, value=0.9)
            return SimpleNamespace(metric=metric, series=[SimpleNamespace(samples=[sample])])

        async def search_trace_ids(self, service: Any, window: Any, **kwargs: Any) -> list[str]:
            return ["a" * 32]

        async def trace(self, service: Any, trace_id: str, window: Any) -> Any:
            span = SimpleNamespace(
                span_id="b" * 16,
                parent_span_id=None,
                operation="POST /orders",
                service="order",
                duration_ms=500.0,
                status="2",
                started_at=now,
            )
            return SimpleNamespace(trace_id=trace_id, spans=[span])

    @asynccontextmanager
    async def telemetry(*args: Any, **kwargs: Any):
        yield Store()

    class Rows:
        def __init__(self, rows: list[Any]) -> None:
            self.rows = rows

        def all(self) -> list[Any]:
            return self.rows

    class Session:
        def scalars(self, statement: Any) -> Rows:
            entity = statement.column_descriptions[0]["entity"]
            if entity is AnomalyEvent:
                return Rows([SimpleNamespace(id=uuid4(), method="zscore", severity="high", violations=["error_rate"], detected_at=now)])
            return Rows([SimpleNamespace(event_id=uuid4(), version="v2", deployed_at=now)])

    @contextmanager
    def db_session(*, organization_id: UUID):
        assert str(organization_id) == scope["organization_id"]
        yield Session()

    monkeypatch.setattr(tools_module, "telemetry_store", telemetry)
    monkeypatch.setattr(tools_module, "get_worker_db_session", db_session)
    tools = tools_module.ProductionInvestigationTools()
    window = TimeWindow.recent(5)
    logs, metrics, traces, deployments = await asyncio.gather(
        tools.logs(scope, window),
        tools.metrics(scope, window),
        tools.traces(scope, window),
        tools.deployments(scope, window),
    )
    assert {rows[0].source for rows in (logs, metrics, traces, deployments)} == {
        "LOKI",
        "PROMETHEUS",
        "TEMPO",
        "DEPLOYMENT",
    }
    assert "PoolExhausted" in logs[0].summary
    assert len(metrics) == 11
    assert any(row.source == "ANOMALY" for row in metrics)


@pytest.mark.asyncio
async def test_read_only_incident_topology_and_history_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.models.incident import Incident, ServiceDependency
    from app.models.telemetry import TelemetryService
    from app.services import investigation_tools as tools_module

    scope = initial()
    tenant = UUID(scope["organization_id"])
    dependency_id = uuid4()

    class Session:
        def scalar(self, statement: Any) -> Any:
            return SimpleNamespace(id=UUID(scope["incident_id"]), title="Pool failure", description="password=secret123", severity="P2", status="INVESTIGATING")

        def scalars(self, statement: Any) -> Any:
            entity = statement.column_descriptions[0]["entity"]
            rows = {
                ServiceDependency: [SimpleNamespace(depends_on_id=dependency_id)],
                TelemetryService: [SimpleNamespace(name="payment")],
                Incident: [SimpleNamespace(id=uuid4(), title="Earlier pool failure", resolution_summary="Rollback fixed the pool")],
            }[entity]
            return SimpleNamespace(all=lambda: rows)

    @contextmanager
    def db_session(*, organization_id: UUID) -> Any:
        assert organization_id == tenant
        yield Session()

    monkeypatch.setattr(tools_module, "get_worker_db_session", db_session)
    tools = tools_module.ProductionInvestigationTools()
    details = await tools.incident_details(scope)
    topology = await tools.topology(scope)
    history = await tools.historical_incidents(scope)
    assert "secret123" not in details["description"]
    assert topology == ["payment"]
    assert history[0]["source_id"].startswith("incident:")


@pytest.mark.asyncio
async def test_investigation_api_derives_tenant_and_queues_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api.v1.endpoints import investigations as endpoint
    from app.models.incident import Incident
    from app.models.investigation import InvestigationRun

    tenant, incident_id = uuid4(), uuid4()
    incident = SimpleNamespace(id=incident_id, organization_id=tenant)
    queued: list[tuple[str, str, str]] = []

    class Context:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *args: object) -> None:
            return None

    class Session:
        saved: InvestigationRun | None = None
        first_lookup = True

        def begin(self) -> Context:
            return Context()

        async def execute(self, statement: Any, params: Any = None) -> None:
            return None

        async def scalar(self, statement: Any) -> Any:
            entity = statement.column_descriptions[0]["entity"]
            if entity is Incident:
                return incident
            if self.first_lookup:
                self.first_lookup = False
                return None
            return self.saved

        def add(self, row: InvestigationRun) -> None:
            self.saved = row
            row.created_at = datetime.now(UTC)

    async def tenant_context(session: Any, org: UUID) -> None:
        assert org == tenant

    async def enqueue(task: Any, *, args: tuple[str, str, str], retry: bool) -> Any:
        queued.append(args)
        return SimpleNamespace(id=uuid4())

    monkeypatch.setattr(endpoint, "set_tenant_context", tenant_context)
    monkeypatch.setattr(endpoint, "run_in_threadpool", enqueue)
    session = Session()
    user = SimpleNamespace(organization_id=tenant)
    created = await endpoint.start_investigation(incident_id, user, session)
    assert created["status"] == "queued"
    assert queued == [(str(tenant), str(incident_id), created["run_id"])]
    assert session.saved is not None and session.saved.organization_id == tenant
    again = await endpoint.start_investigation(incident_id, user, session)
    assert again["status"] == "already_running"
    assert len(queued) == 1
    result = await endpoint.get_investigation(incident_id, UUID(created["run_id"]), user, session)
    assert result["status"] == "queued"
