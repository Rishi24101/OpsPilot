"""API-compatible routes for the explicit standalone demonstration runtime."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from app.demo.runtime import DEPENDENCIES, ORG, SCENARIOS, SERVICES, DemoRuntime, iso
from app.services.knowledge_processing import decode_document
from app.services.model_provider import redact
from app.services.remediation import RemediationPlan

router = APIRouter(tags=["Standalone Demo"])


def runtime(request: Request) -> DemoRuntime:
    return request.app.state.demo_runtime


Store = Annotated[DemoRuntime, Depends(runtime)]


def user(store: Store, authorization: Annotated[str | None, Header()] = None) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Demo login required.")
    try:
        return store.user(authorization[7:])
    except LookupError as exc:
        raise HTTPException(401, str(exc)) from exc


Actor = Annotated[dict, Depends(user)]


def require(actor: dict, *roles: str) -> None:
    if actor["role"] not in roles:
        raise HTTPException(403, "This demo role cannot perform that action.")


def incident(store: DemoRuntime, incident_id: UUID) -> dict:
    row = store.incidents.get(str(incident_id))
    if row is None:
        raise HTTPException(404, "Incident was not found.")
    return row


def current_run(store: DemoRuntime, incident_id: UUID, run_id: UUID | None = None) -> dict:
    rows = [row for row in store.runs.values() if row["incident_id"] == str(incident_id)]
    row = store.runs.get(str(run_id)) if run_id else (rows[-1] if rows else None)
    if row is None or row["incident_id"] != str(incident_id):
        raise HTTPException(404, "Completed investigation was not found.")
    return row


def analysis(store: DemoRuntime, incident_id: UUID):
    incident(store, incident_id)
    result = store.rcas.get(str(incident_id))
    if result is None:
        raise HTTPException(404, "RCA requires an investigation.")
    return result


async def plan(store: DemoRuntime, incident_id: UUID, plan_id: UUID) -> RemediationPlan:
    row = await store.plan_repo.get(ORG, plan_id)
    if row is None or row.incident_id != incident_id:
        raise HTTPException(404, "Remediation plan was not found.")
    return row


class LoginInput(BaseModel):
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)
    role: str = "SRE_LEAD"


class RefreshInput(BaseModel):
    refresh_token: str


class InjectionInput(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
    omit_traces: bool = False
    provider_outage: bool = False


class TransitionInput(BaseModel):
    status: str
    version: int
    summary: str | None = None


class ProposalInput(BaseModel):
    investigation_id: UUID
    hypothesis_id: str
    idempotency_key: str = Field(min_length=1, max_length=128)


class HashInput(BaseModel):
    plan_hash: str


class RollbackHashInput(BaseModel):
    rollback_hash: str


class RejectInput(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


class SearchInput(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    service_name: str | None = None
    limit: int = Field(default=8, ge=1, le=20)
    rerank: bool = True


@router.post("/auth/login")
async def login(body: LoginInput, store: Store) -> dict:
    try:
        return store.login(body.email, body.role)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/auth/refresh")
async def refresh(body: RefreshInput, store: Store) -> dict:
    try:
        return store.refresh(body.refresh_token)
    except LookupError as exc:
        raise HTTPException(401, str(exc)) from exc


@router.get("/auth/me")
async def me(actor: Actor) -> dict:
    return actor


@router.post("/auth/streaming-ticket")
async def ticket(actor: Actor) -> dict:
    return {"ticket": "demo-streaming-disabled", "expires_in": 1}


@router.get("/demo/scenarios")
async def scenarios(actor: Actor) -> list[dict]:
    return [{"key": row.key, "title": row.title, "service": row.service, "severity": row.severity,
             "cause": row.cause} for row in SCENARIOS.values()]


@router.post("/demo/scenarios/{key}/inject", status_code=201)
async def inject(key: str, body: InjectionInput, request: Request, actor: Actor, store: Store) -> dict:
    require(actor, "OPERATOR", "SRE_LEAD", "ADMIN")
    if key not in SCENARIOS:
        raise HTTPException(404, "Unknown demo scenario.")
    try:
        row = await store.inject(key, body.idempotency_key, request.state.correlation_id,
                                 omit_traces=body.omit_traces, provider_outage=body.provider_outage)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    original_correlation = store.events[row["id"]][0]["detail"]["correlation_id"]
    return {"incident_id": row["id"], "incident": row, "correlation_id": original_correlation}


@router.get("/services")
async def services(actor: Actor, store: Store) -> list[dict]:
    return [store.service_view(name) for name in SERVICES]


@router.get("/services/{service_id}/dependencies")
async def dependencies(service_id: UUID, actor: Actor) -> list[str]:
    name = next((name for name, value in SERVICES.items() if value == service_id), None)
    if name is None:
        raise HTTPException(404, "Service was not found.")
    return [str(SERVICES[dependency]) for consumer, dependency in DEPENDENCIES if consumer == name]


@router.get("/incidents")
async def incidents(actor: Actor, store: Store, status: str | None = None, severity: str | None = None,
                    search: str | None = None) -> list[dict]:
    rows = list(store.incidents.values())
    if status:
        rows = [row for row in rows if row["status"] == status]
    if severity:
        rows = [row for row in rows if row["severity"] == severity]
    if search:
        rows = [row for row in rows if search.lower() in (row["title"] + " " + row["description"]).lower()]
    return list(reversed(rows))


@router.get("/incidents/dashboard")
async def dashboard(actor: Actor, store: Store) -> dict:
    rows = list(store.incidents.values())
    return {"total": len(rows), "active": sum(row["status"] not in ("RESOLVED", "CLOSED") for row in rows),
            "critical": sum(row["severity"] == "P1" and row["status"] not in ("RESOLVED", "CLOSED") for row in rows)}


@router.get("/incidents/{incident_id}")
async def get_incident(incident_id: UUID, actor: Actor, store: Store) -> dict:
    return incident(store, incident_id)


@router.get("/incidents/{incident_id}/history")
async def history(incident_id: UUID, actor: Actor, store: Store) -> list[dict]:
    incident(store, incident_id)
    return store.events.get(str(incident_id), [])


@router.post("/incidents/{incident_id}/transitions")
async def transition(incident_id: UUID, body: TransitionInput, request: Request, actor: Actor, store: Store) -> dict:
    require(actor, "OPERATOR", "SRE_LEAD", "ADMIN")
    row = incident(store, incident_id)
    if body.version != row["version"]:
        raise HTTPException(409, "Incident version changed.")
    if body.status == "RESOLVED" and not any(
        item.status.value == "completed" and item.verification and item.verification.status == "recovered"
        for item in await store.plan_repo.list_plans(ORG, incident_id)
    ):
        raise HTTPException(409, "Recovery must be verified before resolution.")
    allowed = {"DETECTED": {"INVESTIGATING", "ESCALATED", "FAILED"},
               "INVESTIGATING": {"DIAGNOSED", "ESCALATED", "FAILED"},
               "DIAGNOSED": {"REMEDIATION_PENDING", "ESCALATED", "FAILED"},
               "REMEDIATION_PENDING": {"REMEDIATING", "ESCALATED", "FAILED"},
               "REMEDIATING": {"VERIFYING", "ESCALATED", "FAILED"},
               "VERIFYING": {"RESOLVED", "ESCALATED", "FAILED"},
               "RESOLVED": {"CLOSED"}}
    if body.status not in allowed.get(row["status"], set()):
        raise HTTPException(409, "Invalid incident transition.")
    row["status"] = body.status
    row["version"] += 1
    if body.status == "RESOLVED":
        row["resolved_at"] = iso(datetime.now(UTC))
        row["resolution_summary"] = redact(body.summary or "Recovery verified.")
    store.emit(str(incident_id), "status_changed", {"status": body.status}, datetime.now(UTC), request.state.correlation_id)
    return row


@router.get("/incidents/{incident_id}/investigations")
async def investigations(incident_id: UUID, actor: Actor, store: Store) -> list[dict]:
    incident(store, incident_id)
    rows = [row for row in store.runs.values() if row["incident_id"] == str(incident_id)]
    return [{key: row[key] for key in ("run_id", "status", "created_at", "completed_at")} for row in reversed(rows)]


@router.post("/incidents/{incident_id}/investigations", status_code=202)
async def start_investigation(incident_id: UUID, request: Request, actor: Actor, store: Store) -> dict:
    require(actor, "OPERATOR", "SRE_LEAD", "ADMIN")
    incident(store, incident_id)
    row = await store.investigate(str(incident_id), request.state.correlation_id)
    return {"run_id": row["run_id"], "status": row["status"]}


@router.get("/incidents/{incident_id}/investigations/{run_id}")
async def investigation(incident_id: UUID, run_id: UUID, actor: Actor, store: Store) -> dict:
    row = current_run(store, incident_id, run_id)
    return {key: value for key, value in row.items() if key not in ("evidence", "findings", "knowledge_references")}


@router.get("/incidents/{incident_id}/investigations/{run_id}/evidence")
async def evidence(incident_id: UUID, run_id: UUID, actor: Actor, store: Store) -> dict:
    row = current_run(store, incident_id, run_id)
    return {"run_id": str(run_id), "evidence": row["evidence"], "findings": row["findings"],
            "knowledge_references": row["knowledge_references"]}


@router.post("/incidents/{incident_id}/investigations/{run_id}/cancel", status_code=202)
async def cancel(incident_id: UUID, run_id: UUID, actor: Actor, store: Store) -> dict:
    require(actor, "OPERATOR", "SRE_LEAD", "ADMIN")
    current_run(store, incident_id, run_id)
    return {"status": "already_complete"}


@router.get("/incidents/{incident_id}/rca")
async def rca(incident_id: UUID, actor: Actor, store: Store, investigation_id: UUID | None = None):
    row = analysis(store, incident_id)
    if investigation_id is not None and row.investigation_id != investigation_id:
        raise HTTPException(404, "RCA for that investigation was not found.")
    return row


@router.get("/incidents/{incident_id}/remediation/plans")
async def plans(incident_id: UUID, actor: Actor, store: Store):
    incident(store, incident_id)
    return await store.plan_repo.list_plans(ORG, incident_id)


@router.post("/incidents/{incident_id}/remediation/plans", status_code=201)
async def propose(incident_id: UUID, body: ProposalInput, actor: Actor, store: Store):
    require(actor, "OPERATOR", "SRE_LEAD", "ADMIN")
    row = analysis(store, incident_id)
    if row.investigation_id != body.investigation_id:
        raise HTTPException(404, "Investigation was not found.")
    if current_run(store, incident_id, body.investigation_id)["status"] != "complete":
        raise HTTPException(409, "An inconclusive investigation cannot propose remediation.")
    hypothesis = next((item for item in row.hypotheses if item.hypothesis_id == body.hypothesis_id), None)
    if hypothesis is None:
        raise HTTPException(422, "Select a cited hypothesis.")
    scenario = store.scenario_by_incident[str(incident_id)]
    citation = store.documents.get(scenario.key)
    if citation is None:
        raise HTTPException(409, "Required cited runbook is missing.")
    try:
        return await store.coordinator.propose(org=ORG, incident=incident_id, investigation=body.investigation_id,
            service_id=SERVICES[scenario.service], service_name=scenario.service, hypothesis=hypothesis,
            runbook_chunk_id=f"{citation['document_id']}:1", runbook_source=citation["file_path"],
            actor=UUID(actor["id"]), idempotency_key=body.idempotency_key)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


async def change(store: DemoRuntime, incident_id: UUID, plan_id: UUID, method: str, *args):
    await plan(store, incident_id, plan_id)
    try:
        return await getattr(store.coordinator, method)(ORG, plan_id, *args)
    except (ValueError, LookupError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/incidents/{incident_id}/remediation/plans/{plan_id}/request-approval")
async def request_approval(incident_id: UUID, plan_id: UUID, actor: Actor, store: Store):
    require(actor, "OPERATOR", "SRE_LEAD", "ADMIN")
    return await change(store, incident_id, plan_id, "request_approval", UUID(actor["id"]))


@router.post("/incidents/{incident_id}/remediation/plans/{plan_id}/approve")
async def approve(incident_id: UUID, plan_id: UUID, body: HashInput, actor: Actor, store: Store):
    require(actor, "SRE_LEAD", "ADMIN")
    return await change(store, incident_id, plan_id, "approve", UUID(actor["id"]), body.plan_hash)


@router.post("/incidents/{incident_id}/remediation/plans/{plan_id}/reject")
async def reject(incident_id: UUID, plan_id: UUID, body: RejectInput, actor: Actor, store: Store):
    require(actor, "OPERATOR", "SRE_LEAD", "ADMIN")
    return await change(store, incident_id, plan_id, "reject", UUID(actor["id"]), body.reason)


@router.post("/incidents/{incident_id}/remediation/plans/{plan_id}/execute")
async def execute(incident_id: UUID, plan_id: UUID, body: HashInput, request: Request, actor: Actor, store: Store):
    require(actor, "OPERATOR", "ADMIN")
    result = await change(store, incident_id, plan_id, "execute", UUID(actor["id"]), body.plan_hash)
    store.after_execution(str(incident_id), request.state.correlation_id,
                          bool(result.verification and result.verification.status == "recovered"))
    return result


@router.post("/incidents/{incident_id}/remediation/plans/{plan_id}/request-rollback")
async def request_rollback(incident_id: UUID, plan_id: UUID, actor: Actor, store: Store):
    require(actor, "OPERATOR", "ADMIN")
    return await change(store, incident_id, plan_id, "request_rollback", UUID(actor["id"]))


@router.post("/incidents/{incident_id}/remediation/plans/{plan_id}/approve-rollback")
async def approve_rollback(incident_id: UUID, plan_id: UUID, body: RollbackHashInput, actor: Actor, store: Store):
    require(actor, "SRE_LEAD", "ADMIN")
    return await change(store, incident_id, plan_id, "approve_rollback", UUID(actor["id"]), body.rollback_hash)


@router.post("/incidents/{incident_id}/remediation/plans/{plan_id}/rollback")
async def rollback(incident_id: UUID, plan_id: UUID, body: RollbackHashInput, actor: Actor, store: Store):
    require(actor, "OPERATOR", "ADMIN")
    return await change(store, incident_id, plan_id, "rollback", UUID(actor["id"]), body.rollback_hash)


@router.get("/incidents/{incident_id}/remediation/plans/{plan_id}/history")
async def plan_history(incident_id: UUID, plan_id: UUID, actor: Actor, store: Store):
    await plan(store, incident_id, plan_id)
    return await store.plan_repo.history(ORG, plan_id)


@router.get("/incidents/{incident_id}/report")
async def report(incident_id: UUID, actor: Actor, store: Store):
    row = analysis(store, incident_id)
    run = current_run(store, incident_id)
    plans = await store.plan_repo.list_plans(ORG, incident_id)
    actions = [event for item in plans for event in await store.plan_repo.history(ORG, item.id)]
    return {"incident_id": str(incident_id), "investigation_id": run["run_id"],
            "summary": incident(store, incident_id), "timeline": row.timeline,
            "affected_services": row.dependencies, "investigation_findings": run["findings"],
            "ranked_hypotheses": row.hypotheses, "supporting_evidence": run["evidence"],
            "knowledge_references": run["knowledge_references"],
            "recommended_remediation": [item.spec for item in plans], "executed_actions": actions,
            "recovery_verification": [{"plan_id": str(item.id), "result": item.verification} for item in plans],
            "lessons_learned": ["Correlated telemetry and cited runbooks reduce unsupported conclusions."],
            "prevention_recommendations": ["Monitor the failure signal and validate recovery after changes."],
            "epistemic_status": row.epistemic_status}


@router.get("/knowledge-base/documents")
async def documents(actor: Actor, store: Store):
    return [{key: value for key, value in row.items() if key != "content"} for row in store.documents.values()]


@router.get("/knowledge-base/documents/{document_id}")
async def document(document_id: str, actor: Actor, store: Store):
    row = store.documents.get(document_id)
    if row is None:
        raise HTTPException(404, "Document was not found.")
    return {key: value for key, value in row.items() if key != "content"}


@router.post("/knowledge-base/documents/upload", status_code=201)
async def upload(request: Request, actor: Actor, store: Store,
                 document_id: str = Query(pattern=r"^[A-Za-z0-9_.-]{1,128}$"),
                 filename: str = Query(min_length=1, max_length=512),
                 title: str = Query(min_length=1, max_length=200),
                 doc_type: str = Query(), service_name: list[str] = Query(default=[])):
    require(actor, "SRE_LEAD", "ADMIN")
    if doc_type not in ("runbook", "post_mortem", "architecture", "rollback_sop", "troubleshooting", "incident_report"):
        raise HTTPException(422, "Unsupported document type.")
    if not filename.lower().endswith((".md", ".txt", ".yaml", ".yml", ".json", ".pdf")):
        raise HTTPException(422, "Unsupported file extension.")
    content = bytearray()
    async for piece in request.stream():
        content.extend(piece)
        if len(content) > 5 * 1024 * 1024:
            raise HTTPException(413, "Document must be between 1 byte and 5 MiB.")
    if not content:
        raise HTTPException(413, "Document must be between 1 byte and 5 MiB.")
    if not service_name or any(name not in SERVICES for name in service_name):
        raise HTTPException(422, "Specify known service names.")
    try:
        text, digest, _ = decode_document(filename, bytes(content))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if any(row["content_hash"] == digest and row["document_id"] != document_id for row in store.documents.values()):
        raise HTTPException(409, "Duplicate content is already indexed.")
    now = iso(datetime.now(UTC))
    old = store.documents.get(document_id)
    row = {"document_id": document_id, "version": str(int(old["version"]) + 1) if old else "1",
           "title": redact(title), "file_path": filename, "doc_type": doc_type,
           "service_names": service_name, "environment": "demo", "incident_category": "general",
           "content_hash": digest, "status": "indexed", "chunk_count": 1,
           "created_at": now, "indexed_at": now, "error": None, "content": text}
    store.documents[document_id] = row
    store.index_document(document_id)
    return {key: value for key, value in row.items() if key != "content"}


@router.post("/knowledge-base/documents/{document_id}/reindex")
async def reindex(document_id: str, actor: Actor, store: Store):
    require(actor, "SRE_LEAD", "ADMIN")
    if document_id in store.documents:
        store.index_document(document_id)
    return await document(document_id, actor, store)


@router.delete("/knowledge-base/documents/{document_id}", status_code=204)
async def delete_document(document_id: str, actor: Actor, store: Store):
    require(actor, "SRE_LEAD", "ADMIN")
    if store.documents.pop(document_id, None) is None:
        raise HTTPException(404, "Document was not found.")
    store.knowledge.store.delete_document(ORG, document_id)
    return Response(status_code=204)


@router.post("/knowledge-base/search")
async def search_knowledge(body: SearchInput, actor: Actor, store: Store):
    return await store.search(body.query, service_name=body.service_name, limit=body.limit)


def selected_scenario(store: DemoRuntime, service_id: UUID):
    name = next((name for name, value in SERVICES.items() if value == service_id), None)
    if name is None:
        raise HTTPException(404, "Service was not found.")
    rows = [key for key, row in store.incidents.items() if row["service_id"] == str(service_id)]
    active = [key for key in rows if store.incidents[key]["status"] not in ("RESOLVED", "CLOSED")]
    incident_id = active[-1] if active else rows[-1] if rows else None
    return name, incident_id, store.scenario_by_incident.get(incident_id) if incident_id else None


@router.get("/telemetry/services/{service_id}/logs")
async def logs(service_id: UUID, actor: Actor, store: Store):
    _, incident_id, _ = selected_scenario(store, service_id)
    return store.telemetry[incident_id]["logs"] if incident_id else []


@router.get("/telemetry/services/{service_id}/metrics")
async def metrics(service_id: UUID, actor: Actor, store: Store, metric: str = "error_rate"):
    name, incident_id, scenario = selected_scenario(store, service_id)
    if metric not in ("requests", "throughput", "errors", "error_rate", "p50", "p95", "p99", "cpu", "memory", "database_utilization", "active_requests"):
        raise HTTPException(422, "Unknown metric.")
    active = incident_id and store.incidents[incident_id]["status"] != "RESOLVED"
    values = {"requests": 180, "throughput": 120, "errors": 60 if active else 1,
              "error_rate": scenario.error_rate if active else .005, "p50": 380 if active else 45,
              "p95": scenario.p95_ms if active else 120, "p99": scenario.p95_ms * 1.3 if active else 180,
              "cpu": scenario.cpu if active else .35, "memory": scenario.memory if active else .42,
              "database_utilization": .98 if active and scenario.key == "database_connections" else .35,
              "active_requests": 65 if active else 12}
    now = datetime.now(UTC)
    samples = [{"timestamp": iso(now - timedelta(minutes=11 - index)), "value": values[metric] * (.75 + index * .02)} for index in range(12)]
    return {"metric": metric, "series": [{"dependency": None, "samples": samples}]}


@router.get("/telemetry/services/{service_id}/errors")
async def errors(service_id: UUID, actor: Actor, store: Store):
    _, incident_id, scenario = selected_scenario(store, service_id)
    return {"by_type": {scenario.error_type: 3} if incident_id else {},
            "scanned_errors": 3 if incident_id else 0, "sample_limit_reached": False}


@router.get("/telemetry/services/{service_id}/health")
async def health(service_id: UUID, actor: Actor, store: Store):
    name, incident_id, scenario = selected_scenario(store, service_id)
    active = bool(incident_id and store.incidents[incident_id]["status"] != "RESOLVED")
    return {"state": "degraded" if active else "healthy",
            "error_rate": scenario.error_rate if active else .005, "throughput": 120}


@router.get("/telemetry/services/{service_id}/traces/{trace_id}")
async def trace(service_id: UUID, trace_id: str, actor: Actor, store: Store):
    name, incident_id, scenario = selected_scenario(store, service_id)
    if not incident_id or store.telemetry[incident_id]["trace_id"] != trace_id or store.telemetry[incident_id]["omit_traces"]:
        raise HTTPException(404, "Trace was not found.")
    return {"trace_id": trace_id, "spans": [{"span_id": UUID(incident_id).hex[:16], "parent_span_id": None,
            "service": name, "operation": scenario.cause, "started_at": store.incidents[incident_id]["first_observed_at"],
            "duration_ms": scenario.p95_ms, "status": "ERROR", "attributes": {"error.type": scenario.error_type}}],
            "truncated": False}


@router.get("/telemetry/services/{service_id}/deployments")
async def deployments(service_id: UUID, actor: Actor, store: Store):
    name, incident_id, scenario = selected_scenario(store, service_id)
    if scenario and scenario.key == "faulty_deployment":
        return [{"service": name, "version": "v2", "deployed_at": store.incidents[incident_id]["first_observed_at"]}]
    return []


@router.get("/anomalies/services/{service_id}/events")
async def anomalies(service_id: UUID, actor: Actor, store: Store):
    _, incident_id, scenario = selected_scenario(store, service_id)
    if not incident_id:
        return []
    return [{"id": str(uuid5(UUID(incident_id), "anomaly")), "service_id": str(service_id), "organization_id": str(ORG),
             "detected_at": store.incidents[incident_id]["first_observed_at"],
             "score": min(1.0, scenario.error_rate + .3), "state": "active" if store.incidents[incident_id]["status"] != "RESOLVED" else "recovered",
             "signals": {"error_rate": scenario.error_rate, "p95_ms": scenario.p95_ms}}]
