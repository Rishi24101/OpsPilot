"""Tenant-scoped operational knowledge ingestion and dense retrieval."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID, uuid5

from app.services.model_provider import ModelProvider, redact

DOC_TYPES = frozenset({"runbook", "post_mortem", "architecture", "rollback_sop"})
CHUNK_NAMESPACE = UUID("f238776c-2d65-4cb1-9c6b-852a4c370f31")
HEADER = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


@dataclass(frozen=True)
class KnowledgeDocument:
    organization_id: UUID
    document_id: str
    title: str
    file_path: str
    doc_type: str
    service_names: tuple[str, ...]
    version: str
    markdown: str


@dataclass(frozen=True)
class KnowledgeChunk:
    organization_id: UUID
    document_id: str
    chunk_id: str
    title: str
    file_path: str
    header_path: str
    doc_type: str
    service_names: tuple[str, ...]
    version: str
    content: str


@dataclass(frozen=True)
class SearchHit:
    chunk: KnowledgeChunk
    similarity_score: float


class KnowledgeStore(Protocol):
    def replace_document(
        self,
        organization_id: UUID,
        document_id: str,
        rows: list[tuple[KnowledgeChunk, list[float]]],
    ) -> None: ...
    def search(
        self,
        organization_id: UUID,
        vector: list[float],
        *,
        service_name: str | None,
        doc_types: tuple[str, ...],
        limit: int,
    ) -> list[SearchHit]: ...


def chunk_markdown(
    document: KnowledgeDocument, *, max_words: int = 512, overlap: int = 100
) -> list[KnowledgeChunk]:
    """Split at Markdown headers, then bounded word windows with overlap."""
    if not document.markdown.strip() or not 0 <= overlap < max_words:
        raise ValueError("Document is empty or chunk settings are invalid.")
    if document.doc_type not in DOC_TYPES or not document.service_names:
        raise ValueError("Document type and service names are required.")
    sections: list[tuple[str, str]] = []
    headers: list[str] = []
    body: list[str] = []

    def flush() -> None:
        if any(line.strip() for line in body):
            sections.append((" > ".join(headers), "\n".join(body).strip()))
        body.clear()

    for line in document.markdown.splitlines():
        match = HEADER.match(line)
        if match:
            flush()
            level = len(match.group(1))
            headers = headers[: level - 1] + [match.group(2).strip()]
        else:
            body.append(line)
    flush()

    chunks: list[KnowledgeChunk] = []
    for header_path, content in sections:
        words = content.split()
        step = max_words - overlap
        for start in range(0, len(words), step):
            window = words[start : start + max_words]
            if not window:
                break
            ordinal = len(chunks)
            chunks.append(
                KnowledgeChunk(
                    organization_id=document.organization_id,
                    document_id=document.document_id,
                    chunk_id=str(
                        uuid5(
                            CHUNK_NAMESPACE,
                            f"{document.organization_id}:{document.document_id}:{ordinal}",
                        )
                    ),
                    title=document.title,
                    file_path=document.file_path,
                    header_path=header_path,
                    doc_type=document.doc_type,
                    service_names=document.service_names,
                    version=document.version,
                    content=redact(" ".join(window)),
                )
            )
            if start + max_words >= len(words):
                break
    if not chunks:
        raise ValueError("Document contains no searchable content.")
    return chunks


class KnowledgeService:
    def __init__(
        self, store: KnowledgeStore, model: ModelProvider, *, dimensions: int = 1536
    ) -> None:
        self.store = store
        self.model = model
        self.dimensions = dimensions

    def _embed(self, text: str, organization_id: UUID) -> list[float]:
        vector = self.model.embed(text, organization_id=organization_id).vector
        if len(vector) != self.dimensions:
            raise ValueError("Embedding dimensions do not match the knowledge collection.")
        return vector

    async def ingest(self, document: KnowledgeDocument) -> int:
        chunks = chunk_markdown(document)
        rows = [
            (chunk, await asyncio.to_thread(self._embed, chunk.content, document.organization_id))
            for chunk in chunks
        ]
        await asyncio.to_thread(
            self.store.replace_document, document.organization_id, document.document_id, rows
        )
        return len(rows)

    async def search(
        self,
        organization_id: UUID,
        query: str,
        *,
        service_name: str | None = None,
        doc_types: tuple[str, ...] = (),
        limit: int = 3,
    ) -> list[SearchHit]:
        if not query.strip() or len(query) > 2000 or not 1 <= limit <= 20:
            raise ValueError("Query or result limit is invalid.")
        if not set(doc_types).issubset(DOC_TYPES):
            raise ValueError("Unknown document type.")
        vector = await asyncio.to_thread(self._embed, query, organization_id)
        return await asyncio.to_thread(
            self.store.search,
            organization_id,
            vector,
            service_name=service_name,
            doc_types=doc_types,
            limit=limit,
        )

    @staticmethod
    def assemble_context(hits: list[SearchHit]) -> str:
        return "\n\n".join(
            f"[KNOWLEDGE CITATION {index}]\nDocument: {hit.chunk.title} ({hit.chunk.version})\n"
            f"Document ID: {hit.chunk.document_id}\nChunk ID: {hit.chunk.chunk_id}\n"
            f"Source File: {hit.chunk.file_path}\nSection: {hit.chunk.header_path}\n"
            f"Similarity: {hit.similarity_score:.4f}\nContent: {hit.chunk.content}"
            for index, hit in enumerate(hits, 1)
        )
