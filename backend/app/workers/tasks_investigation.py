"""Celery execution of bounded LangGraph investigations."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import structlog
from redis import Redis
from sqlalchemy import or_, select

from app.core.config import get_settings
from app.dependencies.knowledge import get_knowledge_service
from app.models.incident import Incident, IncidentNotification, ServiceDependency
from app.models.investigation import InvestigationRun
from app.models.telemetry import TelemetryService
from app.repositories.investigation_checkpoint import RedisCheckpointSaver
from app.services.investigation_tools import ProductionInvestigationTools
from app.services.investigations import InvestigationState, InvestigationWorkflow
from app.services.model_provider import redact
from app.workers.celery_app import celery_app
from app.workers.db import get_worker_db_session

logger = structlog.get_logger(__name__)


class InvestigationCancelled(Exception):
    """An authorized user cancelled the persisted run."""


def stream_key(organization_id: UUID, run_id: UUID) -> str:
    return f"opspilot:investigation:{organization_id}:{run_id}:events"


@celery_app.task(name="app.workers.tasks_investigation.run", soft_time_limit=95, time_limit=105)
def run_investigation(organization_id: str, incident_id: str, run_id: str) -> str:
    org, incident_uuid, run_uuid = UUID(organization_id), UUID(incident_id), UUID(run_id)
    with get_worker_db_session(organization_id=org) as db:
        run = db.scalar(
            select(InvestigationRun)
            .where(
                InvestigationRun.id == run_uuid,
                InvestigationRun.organization_id == org,
                InvestigationRun.incident_id == incident_uuid,
            )
            .with_for_update()
        )
        if run is None or run.status != "queued":
            return "not_queued"
        incident = db.scalar(
            select(Incident).where(Incident.id == incident_uuid, Incident.organization_id == org)
        )
        service = (
            db.scalar(
                select(TelemetryService).where(
                    TelemetryService.id == incident.service_id,
                    TelemetryService.organization_id == org,
                )
            )
            if incident
            else None
        )
        if incident is None or service is None:
            run.status = "failed"
            run.error_summary = "Incident or service was unavailable."
            run.completed_at = datetime.now(UTC)
            return "failed"
        run.status = "running"
        run.started_at = datetime.now(UTC)
        links = db.scalars(
            select(ServiceDependency)
            .where(
                ServiceDependency.organization_id == org,
                or_(
                    ServiceDependency.service_id == service.id,
                    ServiceDependency.depends_on_id == service.id,
                ),
            )
            .limit(20)
        ).all()
        adjacent_ids = {
            linked
            for link in links
            for linked in (link.service_id, link.depends_on_id)
            if linked != service.id
        }
        neighbors = (
            db.scalars(
                select(TelemetryService).where(
                    TelemetryService.organization_id == org,
                    TelemetryService.id.in_(adjacent_ids),
                )
            ).all()
            if adjacent_ids
            else []
        )
        initial: InvestigationState = {
            "organization_id": str(org),
            "incident_id": str(incident_uuid),
            "run_id": str(run_uuid),
            "investigation_id": str(run_uuid),
            "service_id": str(service.id),
            "service_name": service.name,
            "environment": service.environment,
            "blast_radius": sorted(row.name for row in neighbors),
            "affected_services": sorted({service.name, *(row.name for row in neighbors)}),
            "title": redact(incident.title),
            "description": redact(incident.description),
            "severity": incident.severity,
            "observed_at": incident.last_observed_at.isoformat(),
            "cycle": 0,
            "evidence": [],
            "agent_findings": [],
            "retrieved_knowledge": [],
            "audit": [],
            "errors": [],
        }

    settings = get_settings()
    client = Redis.from_url(settings.REDIS_URL)
    key = stream_key(org, run_uuid)

    async def publish(step: dict[str, str]) -> None:
        await asyncio.to_thread(
            client.xadd, key, {"event": json.dumps(step)}, maxlen=1000, approximate=True
        )
        await asyncio.to_thread(client.expire, key, 86400)

    def persist_progress(delta: dict[str, Any]) -> None:
        with get_worker_db_session(organization_id=org) as db:
            row = db.scalar(select(InvestigationRun).where(InvestigationRun.id == run_uuid, InvestigationRun.organization_id == org).with_for_update())
            if row is None or row.status == "cancelled":
                raise InvestigationCancelled()
            if row.status != "running":
                return
            row.audit_timeline = [*(row.audit_timeline or []), *delta.get("audit", [])][-1000:]
            row.evidence = [*(row.evidence or []), *delta.get("evidence", [])][-500:]
            row.findings = [*(row.findings or []), *delta.get("agent_findings", [])][-500:]
            if "retrieved_knowledge" in delta:
                row.knowledge_refs = list(delta["retrieved_knowledge"])
            if "report" in delta:
                row.report = dict(delta["report"])
            if "llm_usage" in delta:
                row.usage = dict(delta["llm_usage"])

    async def progress(delta: dict[str, Any]) -> None:
        await asyncio.to_thread(persist_progress, delta)

    try:
        knowledge = get_knowledge_service()
        workflow = InvestigationWorkflow(
            ProductionInvestigationTools(),
            knowledge,
            knowledge.model,
            checkpointer=RedisCheckpointSaver(client),
            prompt_budget_bytes=settings.LLM_INPUT_TOKEN_BUDGET,
            max_cycles=settings.INVESTIGATION_MAX_CYCLES,
            max_seconds=settings.INVESTIGATION_MAX_SECONDS,
            tool_timeout_seconds=settings.INVESTIGATION_TOOL_TIMEOUT_SECONDS,
        )
        result = asyncio.run(workflow.run(initial, on_audit=publish, on_progress=progress))
        report = result["report"]
        status = "complete" if report["status"] != "INCONCLUSIVE" else "inconclusive"
        with get_worker_db_session(organization_id=org) as db:
            row = db.scalar(
                select(InvestigationRun)
                .where(InvestigationRun.id == run_uuid, InvestigationRun.organization_id == org)
                .with_for_update()
            )
            if row is None:
                return "missing"
            if row.status == "cancelled":
                return "cancelled"
            row.status = status
            row.report = report
            row.evidence = result.get("evidence", [])[-500:]
            row.findings = result.get("agent_findings", [])[-500:]
            row.knowledge_refs = result.get("retrieved_knowledge", [])
            row.usage = result.get("llm_usage", {})
            row.audit_timeline = result.get("audit", [])[-1000:]
            row.completed_at = datetime.now(UTC)
            if status == "inconclusive":
                db.add(
                    IncidentNotification(
                        organization_id=org,
                        incident_id=incident_uuid,
                        kind="investigation_inconclusive",
                        detail={"run_id": str(run_uuid)},
                    )
                )
        asyncio.run(
            publish(
                {
                    "timestamp": datetime.now(UTC).isoformat(),
                    "agent": "workflow",
                    "action": "COMPLETE",
                    "summary": status,
                }
            )
        )
        return status
    except InvestigationCancelled:
        with suppress(Exception):
            asyncio.run(publish({"timestamp": datetime.now(UTC).isoformat(), "agent": "workflow", "action": "CANCELLED", "summary": "Investigation cancelled."}))
        return "cancelled"
    except Exception:
        logger.error(
            "Investigation run failed", run_id=str(run_uuid), incident_id=str(incident_uuid)
        )
        with get_worker_db_session(organization_id=org) as db:
            row = db.scalar(
                select(InvestigationRun)
                .where(InvestigationRun.id == run_uuid, InvestigationRun.organization_id == org)
                .with_for_update()
            )
            if row is not None and row.status != "cancelled":
                row.status = "failed"
                row.error_summary = "Investigation execution failed or timed out."
                row.completed_at = datetime.now(UTC)
        with suppress(Exception):
            asyncio.run(
                publish(
                    {
                        "timestamp": datetime.now(UTC).isoformat(),
                        "agent": "workflow",
                        "action": "FAILED",
                        "summary": "Investigation execution failed.",
                    }
                )
            )
        return "failed"
    finally:
        client.close()  # type: ignore[no-untyped-call]
