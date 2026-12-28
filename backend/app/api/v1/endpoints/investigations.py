"""Tenant-scoped investigation dispatch, results, and sanitized SSE events."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request
from kombu.exceptions import OperationalError
from redis.exceptions import RedisError
from sqlalchemy import select, text
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from app.core.exceptions import ExternalServiceError, NotFoundError
from app.core.redis import get_redis_client
from app.db.session import set_tenant_context
from app.dependencies.auth import DbSession
from app.dependencies.rbac import Permission, require_permission
from app.models.incident import Incident
from app.models.investigation import InvestigationRun
from app.models.user import User
from app.services.model_provider import redact
from app.services.streaming import consume_streaming_ticket
from app.workers.tasks_investigation import run_investigation, stream_key

router = APIRouter(prefix="/incidents/{incident_id}/investigations", tags=["Investigations"])
Runner = Annotated[User, Depends(require_permission(Permission.INVESTIGATION_RUN))]
Reader = Annotated[User, Depends(require_permission(Permission.INVESTIGATION_READ))]


@router.post("", status_code=202)
async def start_investigation(
    incident_id: UUID, user: Runner, session: DbSession
) -> dict[str, str]:
    org = user.organization_id
    run_id: UUID
    queued = False
    async with session.begin():
        await set_tenant_context(session, org)
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:scope))"),
            {"scope": f"{org}:{incident_id}"},
        )
        incident = await session.scalar(
            select(Incident).where(Incident.id == incident_id, Incident.organization_id == org)
        )
        if incident is None:
            raise NotFoundError("Incident was not found.")
        active = await session.scalar(
            select(InvestigationRun)
            .where(
                InvestigationRun.organization_id == org,
                InvestigationRun.incident_id == incident_id,
                InvestigationRun.status.in_(("queued", "running")),
            )
            .order_by(InvestigationRun.created_at.desc())
        )
        if active is not None:
            run_id = active.id
        else:
            run_id = uuid4()
            session.add(
                InvestigationRun(
                    id=run_id,
                    organization_id=org,
                    incident_id=incident_id,
                    status="queued",
                    evidence=[],
                    findings=[],
                    knowledge_refs=[],
                    usage={},
                    audit_timeline=[],
                )
            )
            queued = True
    if queued:
        try:
            await run_in_threadpool(
                run_investigation.apply_async,
                args=(str(org), str(incident_id), str(run_id)),
                retry=False,
            )
        except OperationalError as exc:
            async with session.begin():
                await set_tenant_context(session, org)
                row = await session.scalar(
                    select(InvestigationRun)
                    .where(InvestigationRun.id == run_id, InvestigationRun.organization_id == org)
                    .with_for_update()
                )
                if row is not None and row.status == "queued":
                    row.status = "failed"
                    row.error_summary = "Investigation queue was unavailable."
                    row.completed_at = datetime.now(UTC)
            raise ExternalServiceError("Could not queue the investigation.") from exc
    return {"run_id": str(run_id), "status": "queued" if queued else "already_running"}


@router.get("")
async def list_investigations(
    incident_id: UUID, user: Reader, session: DbSession,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[dict[str, object]]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        incident = await session.scalar(select(Incident.id).where(Incident.id == incident_id, Incident.organization_id == user.organization_id))
        if incident is None:
            raise NotFoundError("Incident was not found.")
        rows = await session.scalars(select(InvestigationRun).where(InvestigationRun.organization_id == user.organization_id, InvestigationRun.incident_id == incident_id).order_by(InvestigationRun.created_at.desc()).limit(limit))
        return [{"run_id": str(row.id), "status": row.status, "created_at": row.created_at.isoformat(), "completed_at": row.completed_at.isoformat() if row.completed_at else None} for row in rows]


@router.get("/{run_id}")
async def get_investigation(
    incident_id: UUID, run_id: UUID, user: Reader, session: DbSession
) -> dict[str, object]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        row = await session.scalar(
            select(InvestigationRun).where(
                InvestigationRun.id == run_id,
                InvestigationRun.incident_id == incident_id,
                InvestigationRun.organization_id == user.organization_id,
            )
        )
        if row is None:
            raise NotFoundError("Investigation was not found.")
        return {
            "run_id": str(row.id),
            "incident_id": str(row.incident_id),
            "status": row.status,
            "report": row.report,
            "evidence_count": len(row.evidence or []),
            "finding_count": len(row.findings or []),
            "knowledge_count": len(row.knowledge_refs or []),
            "usage": row.usage or {},
            "audit_timeline": row.audit_timeline,
            "error_summary": row.error_summary,
            "created_at": row.created_at.isoformat(),
            "completed_at": row.completed_at.isoformat() if row.completed_at else None,
        }


@router.get("/{run_id}/evidence")
async def get_investigation_evidence(
    incident_id: UUID, run_id: UUID, user: Reader, session: DbSession,
) -> dict[str, object]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        row = await session.scalar(select(InvestigationRun).where(InvestigationRun.id == run_id, InvestigationRun.incident_id == incident_id, InvestigationRun.organization_id == user.organization_id))
        if row is None:
            raise NotFoundError("Investigation was not found.")
        return {"run_id": str(row.id), "evidence": row.evidence or [], "findings": row.findings or [], "knowledge_references": row.knowledge_refs or []}


@router.post("/{run_id}/cancel", status_code=202)
async def cancel_investigation(
    incident_id: UUID, run_id: UUID, user: Runner, session: DbSession,
) -> dict[str, str]:
    cancelled = False
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        row = await session.scalar(select(InvestigationRun).where(InvestigationRun.id == run_id, InvestigationRun.incident_id == incident_id, InvestigationRun.organization_id == user.organization_id).with_for_update())
        if row is None:
            raise NotFoundError("Investigation was not found.")
        if row.status in ("queued", "running"):
            row.status = "cancelled"
            row.completed_at = datetime.now(UTC)
            row.error_summary = "Cancelled by an authorized investigator."
            cancelled = True
        status = row.status
    if cancelled:
        try:
            redis = get_redis_client()
            await redis.xadd(stream_key(user.organization_id, run_id), {"event": json.dumps({"timestamp": datetime.now(UTC).isoformat(), "agent": "workflow", "action": "CANCELLED", "summary": "Investigation cancelled."})}, maxlen=1000, approximate=True)
        except RedisError:
            pass  # PostgreSQL status is authoritative when the optional stream is unavailable.
    return {"run_id": str(run_id), "status": status}


@router.get("/{run_id}/stream")
async def stream_investigation(
    incident_id: UUID,
    run_id: UUID,
    request: Request,
    session: DbSession,
    ticket: Annotated[str, Query(min_length=10, max_length=200)],
) -> StreamingResponse:
    identity = await consume_streaming_ticket(ticket, incident_id)
    async with session.begin():
        await set_tenant_context(session, identity.organization_id)
        run = await session.scalar(
            select(InvestigationRun).where(
                InvestigationRun.id == run_id,
                InvestigationRun.incident_id == incident_id,
                InvestigationRun.organization_id == identity.organization_id,
            )
        )
        if run is None:
            raise NotFoundError("Investigation was not found.")
    key = stream_key(identity.organization_id, run_id)

    async def events() -> AsyncIterator[str]:
        redis = get_redis_client()
        cursor = "0-0"
        async with asyncio.timeout(300):
            while not await request.is_disconnected():
                try:
                    batches = await redis.xread({key: cursor}, count=20, block=10000)
                except Exception as exc:
                    raise ExternalServiceError("Investigation stream is unavailable.") from exc
                if not batches:
                    yield ": keepalive\n\n"
                    continue
                for _, messages in batches:
                    for message_id, fields in messages:
                        cursor = (
                            message_id.decode() if isinstance(message_id, bytes) else message_id
                        )
                        payload = fields.get(b"event", fields.get("event"))
                        if payload is None:
                            continue
                        parsed = json.loads(payload)
                        if not isinstance(parsed, dict):
                            continue
                        event = {
                            "timestamp": str(parsed.get("timestamp", ""))[:40],
                            "agent": str(parsed.get("agent", ""))[:40],
                            "action": str(parsed.get("action", ""))[:40],
                            "tool_name": str(parsed.get("tool_name", ""))[:40],
                            "evidence_id": str(parsed.get("evidence_id", ""))[:128],
                            "summary": redact(str(parsed.get("summary", "")))[:300],
                        }
                        kind = (
                            "complete"
                            if event.get("action") == "COMPLETE"
                            else "failed"
                            if event.get("action") == "FAILED"
                            else "cancelled"
                            if event.get("action") == "CANCELLED"
                            else "activity"
                        )
                        yield f"id: {cursor}\nevent: {kind}\ndata: {json.dumps(event, separators=(',', ':'))}\n\n"
                        if kind in {"complete", "failed", "cancelled"}:
                            return

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
