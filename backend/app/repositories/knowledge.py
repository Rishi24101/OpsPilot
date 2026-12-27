"""Qdrant production adapter and an explicit in-memory test adapter."""

from __future__ import annotations

import math
from dataclasses import asdict
from threading import Lock
from uuid import UUID

from qdrant_client import QdrantClient, models

from app.services.knowledge_base import KnowledgeChunk, SearchHit


class InMemoryKnowledgeStore:
    """Network-free store, injected by tests; never selected by production wiring."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[KnowledgeChunk, list[float]]] = {}

    def replace_document(
        self,
        organization_id: UUID,
        document_id: str,
        rows: list[tuple[KnowledgeChunk, list[float]]],
    ) -> None:
        if any(
            c.organization_id != organization_id or c.document_id != document_id for c, _ in rows
        ):
            raise ValueError("Document replacement has mismatched tenant metadata.")
        self.rows = {
            key: value
            for key, value in self.rows.items()
            if not (
                value[0].organization_id == organization_id and value[0].document_id == document_id
            )
        }
        self.rows.update({chunk.chunk_id: (chunk, vector) for chunk, vector in rows})

    def search(
        self,
        organization_id: UUID,
        vector: list[float],
        *,
        service_name: str | None,
        doc_types: tuple[str, ...],
        limit: int,
    ) -> list[SearchHit]:
        def cosine(left: list[float], right: list[float]) -> float:
            numerator = sum(a * b for a, b in zip(left, right, strict=True))
            length = math.sqrt(sum(a * a for a in left) * sum(b * b for b in right))
            return numerator / length if length else 0.0

        hits = [
            SearchHit(chunk, cosine(vector, stored))
            for chunk, stored in self.rows.values()
            if chunk.organization_id == organization_id
            and (service_name is None or service_name in chunk.service_names)
            and (not doc_types or chunk.doc_type in doc_types)
        ]
        return sorted(hits, key=lambda hit: hit.similarity_score, reverse=True)[:limit]

    def delete_document(self, organization_id: UUID, document_id: str) -> None:
        self.rows = {key: row for key, row in self.rows.items() if not (row[0].organization_id == organization_id and row[0].document_id == document_id)}

    def list_chunks(self, organization_id: UUID, *, limit: int = 1000) -> list[KnowledgeChunk]:
        return [row[0] for row in self.rows.values() if row[0].organization_id == organization_id][:limit]


class QdrantKnowledgeStore:
    """Dense cosine collection with mandatory server-side tenant pre-filtering."""

    def __init__(
        self,
        *,
        url: str,
        api_key: str | None = None,
        collection: str = "opspilot_knowledge_base",
        dimensions: int = 1536,
        timeout: int = 10,
        client: QdrantClient | None = None,
    ) -> None:
        self.client = client or QdrantClient(url=url, api_key=api_key, timeout=timeout)
        self.collection = collection
        self.dimensions = dimensions
        self._ready = False
        self._initialization_lock = Lock()

    def ensure_collection(self) -> None:
        if self._ready:
            return
        with self._initialization_lock:
            if self._ready:
                return
            if not self.client.collection_exists(self.collection):
                self.client.create_collection(
                    collection_name=self.collection,
                    vectors_config=models.VectorParams(
                        size=self.dimensions, distance=models.Distance.COSINE
                    ),
                )
            info = self.client.get_collection(self.collection)
            vectors = info.config.params.vectors
            if (
                getattr(vectors, "size", None) != self.dimensions
                or getattr(vectors, "distance", None) != models.Distance.COSINE
            ):
                raise ValueError("Existing Qdrant collection has incompatible vector settings.")
            for field in ("organization_id", "service_names", "doc_type", "document_id", "environment", "incident_category"):
                if field not in (info.payload_schema or {}):
                    self.client.create_payload_index(
                        collection_name=self.collection,
                        field_name=field,
                        field_schema=models.PayloadSchemaType.KEYWORD,
                    )
            self._ready = True

    @staticmethod
    def _filter(
        organization_id: UUID,
        *,
        document_id: str | None = None,
        service_name: str | None = None,
        doc_types: tuple[str, ...] = (),
    ) -> models.Filter:
        must: list[models.Condition] = [
            models.FieldCondition(
                key="organization_id", match=models.MatchValue(value=str(organization_id))
            )
        ]
        if document_id is not None:
            must.append(
                models.FieldCondition(key="document_id", match=models.MatchValue(value=document_id))
            )
        if service_name is not None:
            must.append(
                models.FieldCondition(
                    key="service_names", match=models.MatchValue(value=service_name)
                )
            )
        if doc_types:
            must.append(
                models.FieldCondition(key="doc_type", match=models.MatchAny(any=list(doc_types)))
            )
        return models.Filter(must=must)

    def replace_document(
        self,
        organization_id: UUID,
        document_id: str,
        rows: list[tuple[KnowledgeChunk, list[float]]],
    ) -> None:
        if any(
            chunk.organization_id != organization_id
            or chunk.document_id != document_id
            or len(vector) != self.dimensions
            for chunk, vector in rows
        ):
            raise ValueError("Document replacement has mismatched tenant or vector metadata.")
        self.ensure_collection()
        self.delete_document(organization_id, document_id)
        self.client.upsert(
            collection_name=self.collection,
            points=[
                models.PointStruct(
                    id=chunk.chunk_id,
                    vector=vector,
                    payload={
                        **asdict(chunk),
                        "organization_id": str(chunk.organization_id),
                        "service_names": list(chunk.service_names),
                    },
                )
                for chunk, vector in rows
            ],
            wait=True,
        )

    def search(
        self,
        organization_id: UUID,
        vector: list[float],
        *,
        service_name: str | None,
        doc_types: tuple[str, ...],
        limit: int,
    ) -> list[SearchHit]:
        if len(vector) != self.dimensions:
            raise ValueError("Embedding dimensions do not match the knowledge collection.")
        self.ensure_collection()
        response = self.client.query_points(
            collection_name=self.collection,
            query=vector,
            query_filter=self._filter(
                organization_id, service_name=service_name, doc_types=doc_types
            ),
            limit=limit,
            with_payload=True,
        )
        hits = []
        for point in response.points:
            payload = dict(point.payload or {})
            if payload.get("organization_id") != str(organization_id):
                continue
            payload["organization_id"] = organization_id
            payload["service_names"] = tuple(payload["service_names"])
            hits.append(SearchHit(KnowledgeChunk(**payload), float(point.score)))
        return hits

    def delete_document(self, organization_id: UUID, document_id: str) -> None:
        self.ensure_collection()
        self.client.delete(
            collection_name=self.collection,
            points_selector=models.FilterSelector(filter=self._filter(organization_id, document_id=document_id)),
            wait=True,
        )

    def list_chunks(self, organization_id: UUID, *, limit: int = 1000) -> list[KnowledgeChunk]:
        self.ensure_collection()
        chunks: list[KnowledgeChunk] = []
        offset = None
        while len(chunks) < limit:
            points, offset = self.client.scroll(
                collection_name=self.collection,
                scroll_filter=self._filter(organization_id),
                limit=min(100, limit - len(chunks)),
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            for point in points:
                payload = dict(point.payload or {})
                if payload.get("organization_id") != str(organization_id):
                    continue
                payload["organization_id"] = organization_id
                payload["service_names"] = tuple(payload["service_names"])
                chunks.append(KnowledgeChunk(**payload))
            if offset is None:
                break
        return chunks
