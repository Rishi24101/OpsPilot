"""Authenticated operational document ingestion and semantic search."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.config import get_settings
from app.db.session import set_tenant_context
from app.dependencies.auth import DbSession
from app.dependencies.rbac import Permission, require_permission
from app.models.incident import Incident, IncidentEvent
from app.models.telemetry import TelemetryService
from app.models.user import User
from app.repositories.knowledge import QdrantKnowledgeStore
from app.repositories.knowledge_catalog import CatalogEntry, PostgresKnowledgeCatalog
from app.services.knowledge_base import KnowledgeService
from app.services.model_provider import OpenAIProvider, redact

router = APIRouter(prefix="/knowledge-base", tags=["Knowledge Base"])
DocType = Literal["runbook", "post_mortem", "architecture", "rollback_sop", "troubleshooting", "incident_report"]


class DocumentInput(BaseModel):
    document_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.-]+$")
    title: str = Field(min_length=1, max_length=200)
    file_path: str = Field(min_length=1, max_length=512)
    doc_type: DocType
    service_names: list[str] = Field(min_length=1, max_length=20)
    version: str = Field(default="v1", min_length=1, max_length=64)
    markdown: str = Field(min_length=1, max_length=500_000)
    environment: str = Field(default="all", min_length=1, max_length=64)
    incident_category: str = Field(default="general", min_length=1, max_length=64)


class SearchInput(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    service_name: str | None = Field(default=None, min_length=1, max_length=128)
    doc_types: list[DocType] = Field(default_factory=list)
    limit: int = Field(default=3, ge=1, le=20)
    environment: str | None = Field(default=None, max_length=64)
    incident_category: str | None = Field(default=None, max_length=64)
    similarity_threshold: float = Field(default=0, ge=0, le=1)
    rerank: bool = True
    context_chars: int = Field(default=12000, ge=500, le=50000)


@lru_cache(maxsize=1)
def get_knowledge_service() -> KnowledgeService:
    """Production wiring fails if Qdrant or OpenAI is unavailable."""
    settings = get_settings()
    key = settings.QDRANT_API_KEY
    return KnowledgeService(
        QdrantKnowledgeStore(
            url=settings.QDRANT_URL,
            api_key=key.get_secret_value() if key else None,
            collection=settings.QDRANT_COLLECTION,
            dimensions=settings.EMBEDDING_DIMENSIONS,
            timeout=settings.QDRANT_TIMEOUT_SECONDS,
        ),
        OpenAIProvider(settings),
        dimensions=settings.EMBEDDING_DIMENSIONS,
        catalog=PostgresKnowledgeCatalog(),
        chunk_words=settings.KNOWLEDGE_CHUNK_WORDS,
        chunk_overlap=settings.KNOWLEDGE_CHUNK_OVERLAP,
        semantic_chunking=settings.KNOWLEDGE_SEMANTIC_CHUNKING,
    )


def _entry_view(entry: CatalogEntry) -> dict[str, object]:
    return {
        "document_id": entry.document_id, "version": entry.version,
        "title": entry.title, "file_path": entry.file_path, "doc_type": entry.doc_type,
        "service_names": entry.service_names, "environment": entry.environment,
        "incident_category": entry.incident_category, "content_hash": entry.content_hash,
        "status": entry.status, "chunk_count": entry.chunk_count,
        "created_at": entry.created_at, "indexed_at": entry.indexed_at, "error": entry.error,
    }


def _results(service: KnowledgeService, hits: list) -> dict[str, object]:
    return {
        "results": [{
            "document_id": hit.chunk.document_id, "chunk_id": hit.chunk.chunk_id,
            "file_path": hit.chunk.file_path, "header_path": hit.chunk.header_path,
            "doc_type": hit.chunk.doc_type, "service_names": hit.chunk.service_names,
            "version": hit.chunk.version, "environment": hit.chunk.environment,
            "incident_category": hit.chunk.incident_category, "source_reference": f"{hit.chunk.file_path}#{hit.chunk.header_path}",
            "content": hit.chunk.content, "similarity_score": hit.similarity_score,
            "relevance_score": hit.similarity_score,
        } for hit in hits],
        "context": service.assemble_context(hits),
    }


@router.post("/documents", status_code=201)
async def ingest_document(
    body: DocumentInput,
    user: Annotated[User, Depends(require_permission(Permission.KNOWLEDGE_WRITE))],
    service: Annotated[KnowledgeService, Depends(get_knowledge_service)],
) -> dict[str, str | int]:
    try:
        entry = await service.ingest_file(
            user.organization_id, body.document_id, body.file_path, body.markdown.encode(),
            title=body.title, doc_type=body.doc_type, service_names=tuple(body.service_names),
            version=body.version, environment=body.environment,
            incident_category=body.incident_category,
        )
    except ValueError as exc:
        raise HTTPException(409 if "Duplicate" in str(exc) or "already exists" in str(exc) else 422, str(exc)) from exc
    return {"document_id": body.document_id, "chunk_count": entry.chunk_count}


@router.post("/documents/upload", status_code=201)
async def upload_document(
    request: Request,
    user: Annotated[User, Depends(require_permission(Permission.KNOWLEDGE_WRITE))],
    service: Annotated[KnowledgeService, Depends(get_knowledge_service)],
    document_id: Annotated[str, Query(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.-]+$")],
    filename: Annotated[str, Query(min_length=1, max_length=512)],
    title: Annotated[str, Query(min_length=1, max_length=200)],
    doc_type: DocType,
    service_name: Annotated[list[str], Query(min_length=1, max_length=20)],
    version: Annotated[str, Query(min_length=1, max_length=64)] = "v1",
    environment: Annotated[str, Query(min_length=1, max_length=64)] = "all",
    incident_category: Annotated[str, Query(min_length=1, max_length=64)] = "general",
) -> dict[str, object]:
    """Stream raw file bytes into memory with a strict cap; no C-drive spool files."""
    limit = get_settings().KNOWLEDGE_MAX_FILE_BYTES
    data = bytearray()
    async for part in request.stream():
        data.extend(part)
        if len(data) > limit:
            raise HTTPException(413, "Knowledge document exceeds file size limit.")
    try:
        entry = await service.ingest_file(
            user.organization_id, document_id, filename, bytes(data), title=title,
            doc_type=doc_type, service_names=tuple(service_name), version=version,
            environment=environment, incident_category=incident_category,
        )
    except ValueError as exc:
        raise HTTPException(409 if "Duplicate" in str(exc) or "already exists" in str(exc) else 422, str(exc)) from exc
    return _entry_view(entry)


@router.get("/documents")
async def list_documents(user: Annotated[User, Depends(require_permission(Permission.KNOWLEDGE_READ))], service: Annotated[KnowledgeService, Depends(get_knowledge_service)]) -> list[dict[str, object]]:
    return [_entry_view(entry) for entry in await service.list_documents(user.organization_id)]


@router.get("/documents/{document_id}")
async def get_document(document_id: str, user: Annotated[User, Depends(require_permission(Permission.KNOWLEDGE_READ))], service: Annotated[KnowledgeService, Depends(get_knowledge_service)], version: str | None = None) -> dict[str, object]:
    entry = await service.get_document(user.organization_id, document_id, version)
    if entry is None:
        raise HTTPException(404, "Knowledge document was not found.")
    return _entry_view(entry)


@router.get("/documents/{document_id}/status")
async def document_status(document_id: str, user: Annotated[User, Depends(require_permission(Permission.KNOWLEDGE_READ))], service: Annotated[KnowledgeService, Depends(get_knowledge_service)]) -> dict[str, object]:
    entry = await service.get_document(user.organization_id, document_id)
    if entry is None:
        raise HTTPException(404, "Knowledge document was not found.")
    return {"document_id": document_id, "version": entry.version, "status": entry.status, "chunk_count": entry.chunk_count, "indexed_at": entry.indexed_at, "error": entry.error}


@router.delete("/documents/{document_id}", status_code=204)
async def delete_document(document_id: str, user: Annotated[User, Depends(require_permission(Permission.KNOWLEDGE_WRITE))], service: Annotated[KnowledgeService, Depends(get_knowledge_service)]) -> Response:
    if not await service.delete_document(user.organization_id, document_id):
        raise HTTPException(404, "Knowledge document was not found.")
    return Response(status_code=204)


@router.post("/documents/{document_id}/reindex")
async def reindex_document(document_id: str, user: Annotated[User, Depends(require_permission(Permission.KNOWLEDGE_WRITE))], service: Annotated[KnowledgeService, Depends(get_knowledge_service)]) -> dict[str, object]:
    entry = await service.reindex_document(user.organization_id, document_id)
    if entry is None:
        raise HTTPException(404, "Knowledge document was not found.")
    return _entry_view(entry)


@router.post("/search")
async def search_knowledge(
    body: SearchInput,
    user: Annotated[User, Depends(require_permission(Permission.KNOWLEDGE_READ))],
    service: Annotated[KnowledgeService, Depends(get_knowledge_service)],
) -> dict[str, object]:
    hits = await service.search_hybrid(
        user.organization_id,
        body.query,
        service_name=body.service_name,
        doc_types=tuple(body.doc_types),
        limit=body.limit,
        environment=body.environment,
        incident_category=body.incident_category,
        similarity_threshold=body.similarity_threshold,
        rerank=body.rerank,
        context_chars=body.context_chars,
    )
    return _results(service, hits)


@router.post("/incidents/{incident_id}/search")
async def search_for_incident(
    incident_id: UUID,
    user: Annotated[User, Depends(require_permission(Permission.INCIDENT_READ))],
    service: Annotated[KnowledgeService, Depends(get_knowledge_service)],
    session: DbSession,
) -> dict[str, object]:
    async with session.begin():
        await set_tenant_context(session, user.organization_id)
        incident = await session.scalar(select(Incident).where(Incident.organization_id == user.organization_id, Incident.id == incident_id))
        if incident is None:
            raise HTTPException(404, "Incident was not found.")
        registered = await session.scalar(select(TelemetryService).where(TelemetryService.organization_id == user.organization_id, TelemetryService.id == incident.service_id))
        events = await session.scalars(select(IncidentEvent).where(IncidentEvent.organization_id == user.organization_id, IncidentEvent.incident_id == incident_id).limit(5))
        query = " ".join([incident.title, incident.description, *[event.explanation for event in events]])[:2000]
        historical = await session.scalars(
            select(Incident).where(
                Incident.organization_id == user.organization_id,
                Incident.service_id == incident.service_id,
                Incident.id != incident_id,
                Incident.status.in_(("RESOLVED", "CLOSED")),
            ).order_by(Incident.created_at.desc()).limit(5)
        )
        history = [{
            "source_id": str(row.id), "source_reference": f"incident:{row.id}",
            "title": redact(row.title), "root_cause_or_resolution": redact(row.resolution_summary or ""),
        } for row in historical]
        environment = registered.environment if registered else None
        name = registered.name if registered else None
    hits = await service.search_hybrid(user.organization_id, query, service_name=name, environment=environment, limit=5)
    return {**_results(service, hits), "historical_incidents": history}
