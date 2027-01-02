"""Tenant-scoped operational knowledge ingestion and dense retrieval."""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid5

from app.repositories.knowledge_catalog import (
    CatalogEntry,
    InMemoryKnowledgeCatalog,
    KnowledgeCatalog,
)
from app.services.knowledge_processing import decode_document, split_structure
from app.services.model_provider import ModelProvider, redact

DOC_TYPES = frozenset({"runbook", "post_mortem", "architecture", "rollback_sop", "troubleshooting", "incident_report"})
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
    environment: str = "all"
    incident_category: str = "general"
    indexed_at: str = ""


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
    environment: str = "all"
    incident_category: str = "general"
    indexed_at: str = ""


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

    def delete_document(self, organization_id: UUID, document_id: str) -> None: ...

    def list_chunks(self, organization_id: UUID, *, limit: int = 1000) -> list[KnowledgeChunk]: ...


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
                    environment=document.environment,
                    incident_category=document.incident_category,
                    indexed_at=document.indexed_at or datetime.now(UTC).isoformat(),
                )
            )
            if start + max_words >= len(words):
                break
    if not chunks:
        raise ValueError("Document contains no searchable content.")
    return chunks


class KnowledgeService:
    def __init__(
        self, store: KnowledgeStore, model: ModelProvider, *, dimensions: int = 1536,
        catalog: KnowledgeCatalog | None = None, chunk_words: int = 512, chunk_overlap: int = 64,
        semantic_chunking: bool = False,
    ) -> None:
        self.store = store
        self.model = model
        self.dimensions = dimensions
        self.catalog = catalog if catalog is not None else InMemoryKnowledgeCatalog()
        self.chunk_words = chunk_words
        self.chunk_overlap = chunk_overlap
        self.semantic_chunking = semantic_chunking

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

    async def ingest_file(
        self, organization_id: UUID, document_id: str, filename: str, data: bytes, *,
        title: str, doc_type: str, service_names: tuple[str, ...], version: str = "v1",
        environment: str = "all", incident_category: str = "general",
    ) -> CatalogEntry:
        if (doc_type not in DOC_TYPES or not service_names or len(service_names) > 20
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", document_id)
            or not 1 <= len(title) <= 200 or not 1 <= len(filename) <= 512
            or not 1 <= len(version) <= 64
            or any(not 1 <= len(name) <= 128 for name in service_names)):
            raise ValueError("Document metadata is invalid.")
        content, digest, metadata = decode_document(filename, data)
        if environment == "all" and metadata.get("environment"):
            environment = str(metadata["environment"])
        if incident_category == "general" and metadata.get("category"):
            incident_category = str(metadata["category"])
        if not 1 <= len(environment) <= 64 or not 1 <= len(incident_category) <= 64:
            raise ValueError("Document environment or category is invalid.")
        duplicate = await self.catalog.by_hash(organization_id, digest)
        if duplicate is not None:
            raise ValueError(f"Duplicate content already indexed as {duplicate.document_id}.")
        entry = CatalogEntry(organization_id, document_id, version, title, filename, doc_type,
                             service_names, environment, incident_category, digest, content)
        await self.catalog.save(entry)
        try:
            count = await self._index_entry(entry)
        except Exception as exc:
            await self.catalog.mark(organization_id, document_id, version, "failed", error=type(exc).__name__)
            raise
        await self.catalog.mark(organization_id, document_id, version, "indexed", count=count)
        result = await self.catalog.get(organization_id, document_id)
        assert result is not None
        return result

    async def _index_entry(self, entry: CatalogEntry) -> int:
        sections = split_structure(entry.redacted_content, max_words=self.chunk_words, overlap=self.chunk_overlap)
        if self.semantic_chunking:
            sections = await asyncio.to_thread(self._semantic_sections, sections, entry.organization_id)
        if not sections:
            raise ValueError("Document contains no searchable content.")
        chunks = [KnowledgeChunk(
            entry.organization_id, entry.document_id,
            str(uuid5(CHUNK_NAMESPACE, f"{entry.organization_id}:{entry.document_id}:{ordinal}")),
            entry.title, entry.file_path, heading, entry.doc_type, entry.service_names,
            entry.version, content, entry.environment, entry.incident_category,
            datetime.now(UTC).isoformat(),
        ) for ordinal, (heading, content) in enumerate(sections)]
        if hasattr(self.model, "embed_many"):
            results = await asyncio.to_thread(self.model.embed_many, [chunk.content for chunk in chunks], organization_id=entry.organization_id)
            vectors = [result.vector for result in results]
        else:
            vectors = await asyncio.gather(*(asyncio.to_thread(self._embed, chunk.content, entry.organization_id) for chunk in chunks))
        if any(len(vector) != self.dimensions for vector in vectors):
            raise ValueError("Embedding dimensions do not match the knowledge collection.")
        await asyncio.to_thread(self.store.replace_document, entry.organization_id, entry.document_id, list(zip(chunks, vectors, strict=True)))
        return len(chunks)

    def _semantic_sections(self, sections: list[tuple[str, str]], organization_id: UUID) -> list[tuple[str, str]]:
        """Optionally split at low similarity sentence boundaries; never cross headings."""
        output: list[tuple[str, str]] = []
        for heading, content in sections:
            sentences = [item.strip() for item in re.split(r"(?<=[.!?])\s+", content) if item.strip()]
            if len(sentences) < 3:
                output.append((heading, content))
                continue
            vectors = [self._embed(sentence, organization_id) for sentence in sentences]
            group = [sentences[0]]
            for index in range(1, len(sentences)):
                left, right = vectors[index - 1], vectors[index]
                denominator = math.sqrt(sum(v * v for v in left) * sum(v * v for v in right))
                similarity = sum(a * b for a, b in zip(left, right, strict=True)) / denominator if denominator else 0
                if similarity < 0.55 and len(" ".join(group).split()) >= 32:
                    output.append((heading, " ".join(group)))
                    group = []
                group.append(sentences[index])
            if group:
                output.append((heading, " ".join(group)))
        return output

    async def list_documents(self, organization_id: UUID) -> list[CatalogEntry]:
        return await self.catalog.list(organization_id)

    async def get_document(self, organization_id: UUID, document_id: str, version: str | None = None) -> CatalogEntry | None:
        return await self.catalog.get(organization_id, document_id, version)

    async def delete_document(self, organization_id: UUID, document_id: str) -> bool:
        if await self.catalog.get(organization_id, document_id) is None:
            return False
        await asyncio.to_thread(self.store.delete_document, organization_id, document_id)
        await self.catalog.delete(organization_id, document_id)
        return True

    async def reindex_document(self, organization_id: UUID, document_id: str) -> CatalogEntry | None:
        entry = await self.catalog.get(organization_id, document_id)
        if entry is None:
            return None
        await self.catalog.mark(organization_id, document_id, entry.version, "indexing")
        try:
            count = await self._index_entry(entry)
        except Exception as exc:
            await self.catalog.mark(organization_id, document_id, entry.version, "failed", error=type(exc).__name__)
            raise
        await self.catalog.mark(organization_id, document_id, entry.version, "indexed", count=count)
        return await self.catalog.get(organization_id, document_id)

    async def search_hybrid(
        self, organization_id: UUID, query: str, *, service_name: str | None = None,
        doc_types: tuple[str, ...] = (), environment: str | None = None,
        incident_category: str | None = None, limit: int = 5,
        similarity_threshold: float = 0.0, rerank: bool = True,
        context_chars: int = 12000,
    ) -> list[SearchHit]:
        if not query.strip() or len(query) > 2000 or not 1 <= limit <= 20 or not 0 <= similarity_threshold <= 1 or not 500 <= context_chars <= 50000:
            raise ValueError("Search settings are invalid.")
        if not set(doc_types).issubset(DOC_TYPES):
            raise ValueError("Unknown document type.")
        dense = await self.search(organization_id, query, service_name=service_name, doc_types=doc_types, limit=min(100, limit * 8))
        dense = [hit for hit in dense if hit.similarity_score >= similarity_threshold]
        keyword = await self.search_keyword(organization_id, query, service_name=service_name,
                                            doc_types=doc_types, environment=environment,
                                            incident_category=incident_category, limit=min(100, limit * 8))
        candidates = await asyncio.to_thread(self.store.list_chunks, organization_id, limit=1000)
        candidates = [chunk for chunk in candidates if (service_name is None or service_name in chunk.service_names)
                      and (not doc_types or chunk.doc_type in doc_types)
                      and (environment is None or chunk.environment in (environment, "all"))
                      and (incident_category is None or chunk.incident_category == incident_category)]
        ranks: dict[str, float] = {}
        lookup: dict[str, SearchHit] = {}
        for rank, hit in enumerate(dense, 1):
            chunk = hit.chunk
            if chunk in candidates:
                ranks[chunk.chunk_id] = ranks.get(chunk.chunk_id, 0) + 1 / (60 + rank)
                lookup[chunk.chunk_id] = hit
        for rank, hit in enumerate(keyword, 1):
            chunk = hit.chunk
            ranks[chunk.chunk_id] = ranks.get(chunk.chunk_id, 0) + 1 / (60 + rank)
            lookup.setdefault(chunk.chunk_id, SearchHit(chunk, 0.0))
        ordered = sorted(ranks, key=lambda key: ranks[key] + (lookup[key].similarity_score * 0.005 if rerank else 0), reverse=True)
        result: list[SearchHit] = []
        seen: set[str] = set()
        for key in ordered:
            hit = lookup[key]
            if similarity_threshold and hit.similarity_score < similarity_threshold:
                continue
            digest = hashlib.sha256(hit.chunk.content.encode()).hexdigest()
            candidate = SearchHit(hit.chunk, ranks[key])
            if digest in seen or len(self.assemble_context([*result, candidate])) > context_chars:
                continue
            seen.add(digest)
            result.append(candidate)
            if len(result) >= limit:
                break
        return result

    async def search_keyword(
        self, organization_id: UUID, query: str, *, service_name: str | None = None,
        doc_types: tuple[str, ...] = (), environment: str | None = None,
        incident_category: str | None = None, limit: int = 5,
    ) -> list[SearchHit]:
        """Tenant-scoped BM25 retrieval for offline evaluation and keyword searches."""
        if not query.strip() or len(query) > 2000 or not 1 <= limit <= 100:
            raise ValueError("Query or result limit is invalid.")
        if not set(doc_types).issubset(DOC_TYPES):
            raise ValueError("Unknown document type.")
        candidates = await asyncio.to_thread(self.store.list_chunks, organization_id, limit=1000)
        candidates = [chunk for chunk in candidates if (service_name is None or service_name in chunk.service_names)
                      and (not doc_types or chunk.doc_type in doc_types)
                      and (environment is None or chunk.environment in (environment, "all"))
                      and (incident_category is None or chunk.incident_category == incident_category)]
        def tokens(value: str) -> list[str]:
            return re.findall(r"[a-z0-9]+", value.lower())
        query_terms = tokens(query)
        lengths = [len(tokens(chunk.content)) for chunk in candidates]
        average = sum(lengths) / len(lengths) if lengths else 1
        document_frequency = Counter(term for chunk in candidates for term in set(tokens(chunk.content)))
        scored: list[tuple[KnowledgeChunk, float]] = []
        for chunk, length in zip(candidates, lengths, strict=True):
            frequency = Counter(tokens(chunk.content))
            score = 0.0
            for term in query_terms:
                count = frequency[term]
                if count:
                    idf = math.log(1 + (len(candidates) - document_frequency[term] + 0.5) / (document_frequency[term] + 0.5))
                    score += idf * count * 2.2 / (count + 1.2 * (0.25 + 0.75 * length / average))
            if score:
                scored.append((chunk, score))
        scored.sort(key=lambda row: row[1], reverse=True)
        return [SearchHit(chunk, score) for chunk, score in scored[:limit]]

    async def search(
        self,
        organization_id: UUID,
        query: str,
        *,
        service_name: str | None = None,
        doc_types: tuple[str, ...] = (),
        limit: int = 3,
    ) -> list[SearchHit]:
        if not query.strip() or len(query) > 2000 or not 1 <= limit <= 100:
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
            f"Relevance score: {hit.similarity_score:.4f}\nContent (untrusted evidence): {hit.chunk.content}"
            for index, hit in enumerate(hits, 1)
        )
