"""Authenticated operational document ingestion and semantic search."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.dependencies.rbac import Permission, require_permission
from app.models.user import User
from app.repositories.knowledge import QdrantKnowledgeStore
from app.services.knowledge_base import KnowledgeDocument, KnowledgeService
from app.services.model_provider import OpenAIProvider

router = APIRouter(prefix="/knowledge-base", tags=["Knowledge Base"])
DocType = Literal["runbook", "post_mortem", "architecture", "rollback_sop"]


class DocumentInput(BaseModel):
    document_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.-]+$")
    title: str = Field(min_length=1, max_length=200)
    file_path: str = Field(min_length=1, max_length=512)
    doc_type: DocType
    service_names: list[str] = Field(min_length=1, max_length=20)
    version: str = Field(default="v1", min_length=1, max_length=64)
    markdown: str = Field(min_length=1, max_length=500_000)


class SearchInput(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    service_name: str | None = Field(default=None, min_length=1, max_length=128)
    doc_types: list[DocType] = Field(default_factory=list)
    limit: int = Field(default=3, ge=1, le=20)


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
    )


@router.post("/documents", status_code=201)
async def ingest_document(
    body: DocumentInput,
    user: Annotated[User, Depends(require_permission(Permission.KNOWLEDGE_WRITE))],
    service: Annotated[KnowledgeService, Depends(get_knowledge_service)],
) -> dict[str, str | int]:
    document = KnowledgeDocument(
        organization_id=user.organization_id,
        document_id=body.document_id,
        title=body.title,
        file_path=body.file_path,
        doc_type=body.doc_type,
        service_names=tuple(body.service_names),
        version=body.version,
        markdown=body.markdown,
    )
    count = await service.ingest(document)
    return {"document_id": body.document_id, "chunk_count": count}


@router.post("/search")
async def search_knowledge(
    body: SearchInput,
    user: Annotated[User, Depends(require_permission(Permission.KNOWLEDGE_READ))],
    service: Annotated[KnowledgeService, Depends(get_knowledge_service)],
) -> dict[str, object]:
    hits = await service.search(
        user.organization_id,
        body.query,
        service_name=body.service_name,
        doc_types=tuple(body.doc_types),
        limit=body.limit,
    )
    return {
        "results": [
            {
                "document_id": hit.chunk.document_id,
                "chunk_id": hit.chunk.chunk_id,
                "file_path": hit.chunk.file_path,
                "header_path": hit.chunk.header_path,
                "doc_type": hit.chunk.doc_type,
                "service_names": hit.chunk.service_names,
                "version": hit.chunk.version,
                "content": hit.chunk.content,
                "similarity_score": hit.similarity_score,
            }
            for hit in hits
        ],
        "context": service.assemble_context(hits),
    }
