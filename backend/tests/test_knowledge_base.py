"""Network-free Phase 06 retrieval, provenance, and isolation tests."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from app.repositories.knowledge import InMemoryKnowledgeStore, QdrantKnowledgeStore
from app.services.knowledge_base import KnowledgeDocument, KnowledgeService, chunk_markdown
from app.services.model_provider import EmbeddingResult, Usage


class KeywordProvider:
    """Deterministic semantic fixture for known golden query vocabulary."""

    vocabulary = (
        "database",
        "connection",
        "pool",
        "starvation",
        "order",
        "rollback",
        "payment",
        "latency",
    )

    def embed(self, text: str, *, organization_id: UUID) -> EmbeddingResult:
        words = set(text.lower().replace("-", " ").split())
        vector = [float(word in words) for word in self.vocabulary]
        return EmbeddingResult(vector, "fixture", Usage(0, 0, 0))


def document(
    org: UUID, doc_id: str, markdown: str, *, service: str = "order-service"
) -> KnowledgeDocument:
    return KnowledgeDocument(
        org, doc_id, doc_id, f"docs/{doc_id}.md", "runbook", (service,), "v1", markdown
    )


def test_chunker_preserves_header_paths_and_redacts_secrets() -> None:
    chunks = chunk_markdown(
        document(
            uuid4(),
            "one",
            "# Order Service\n## Database\nConnection pool failed. password=secret123",
        )
    )
    assert chunks[0].header_path == "Order Service > Database"
    assert "secret123" not in chunks[0].content
    assert chunks[0].file_path == "docs/one.md"


def test_chunker_splits_long_sections_with_overlap() -> None:
    chunks = chunk_markdown(
        document(uuid4(), "long", "# Header\n" + " ".join(str(i) for i in range(12))),
        max_words=5,
        overlap=2,
    )
    assert len(chunks) == 4
    assert chunks[0].content.split()[-2:] == chunks[1].content.split()[:2]


@pytest.mark.asyncio
async def test_retrieval_recall_tenant_filter_and_document_replacement() -> None:
    tenant_a, tenant_b = uuid4(), uuid4()
    store = InMemoryKnowledgeStore()
    service = KnowledgeService(store, KeywordProvider(), dimensions=8)
    await service.ingest(
        document(
            tenant_a,
            "order-pool",
            "# Recovery\nOrder database connection pool starvation. Rollback the last deployment.",
        )
    )
    await service.ingest(
        document(
            tenant_a,
            "payment-latency",
            "# Recovery\nPayment latency from a slow upstream.",
            service="payment-service",
        )
    )
    await service.ingest(
        document(tenant_b, "private-pool", "# Recovery\nOrder database connection pool starvation.")
    )

    hits = await service.search(
        tenant_a,
        "DB database connection pool starvation",
        service_name="order-service",
        doc_types=("runbook",),
    )
    assert hits[0].chunk.document_id == "order-pool"
    assert all(hit.chunk.organization_id == tenant_a for hit in hits)
    assert "docs/order-pool.md" in service.assemble_context(hits)
    assert "private-pool" not in service.assemble_context(hits)
    assert len(hits) == 1

    await service.ingest(document(tenant_a, "order-pool", "# Updated\nOrder rollback guidance."))
    replacement = await service.search(tenant_a, "order rollback")
    assert len([hit for hit in replacement if hit.chunk.document_id == "order-pool"]) == 1
    assert replacement[0].chunk.header_path == "Updated"


@pytest.mark.asyncio
async def test_invalid_dimensions_and_filters_fail_closed() -> None:
    service = KnowledgeService(InMemoryKnowledgeStore(), KeywordProvider(), dimensions=1536)
    with pytest.raises(ValueError, match="dimensions"):
        await service.search(uuid4(), "valid query")
    with pytest.raises(ValueError, match="Unknown document"):
        await service.search(uuid4(), "valid query", doc_types=("untrusted",))


@pytest.mark.asyncio
async def test_qdrant_local_mode_enforces_tenant_filter() -> None:
    from qdrant_client import QdrantClient

    tenant_a, tenant_b = uuid4(), uuid4()
    store = QdrantKnowledgeStore(url="http://unused", dimensions=8, client=QdrantClient(":memory:"))
    service = KnowledgeService(store, KeywordProvider(), dimensions=8)
    await service.ingest(
        document(tenant_a, "a", "# Pool\nOrder database connection pool starvation.")
    )
    await service.ingest(
        document(tenant_b, "b", "# Pool\nOrder database connection pool starvation.")
    )
    hits = await service.search(tenant_a, "Order database connection pool starvation")
    assert [hit.chunk.document_id for hit in hits] == ["a"]
    assert hits[0].similarity_score > 0.85
    assert hits[0].chunk.header_path == "Pool"


@pytest.mark.asyncio
async def test_api_uses_authenticated_tenant_and_enforces_write_role() -> None:
    from httpx import ASGITransport, AsyncClient

    from app.api.v1.endpoints.knowledge_base import get_knowledge_service
    from app.dependencies.auth import get_current_user
    from app.main import app
    from app.models.user import User, UserRole

    tenant = uuid4()
    user = User(
        id=uuid4(),
        organization_id=tenant,
        full_name="Knowledge Tester",
        email="knowledge@example.test",
        password_hash="unused",
        role=UserRole.VIEWER,
    )
    service = KnowledgeService(InMemoryKnowledgeStore(), KeywordProvider(), dimensions=8)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_knowledge_service] = lambda: service
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            body = {
                "document_id": "order-pool",
                "title": "Order pool",
                "file_path": "docs/order-pool.md",
                "doc_type": "runbook",
                "service_names": ["order-service"],
                "markdown": "# Recovery\nOrder database connection pool starvation.",
            }
            denied = await client.post("/api/v1/knowledge-base/documents", json=body)
            assert denied.status_code == 403
            user.role = UserRole.ADMIN
            created = await client.post("/api/v1/knowledge-base/documents", json=body)
            assert created.status_code == 201
            user.role = UserRole.VIEWER
            found = await client.post(
                "/api/v1/knowledge-base/search", json={"query": "Order database pool"}
            )
            assert found.status_code == 200
            assert found.json()["results"][0]["document_id"] == "order-pool"
    finally:
        app.dependency_overrides.clear()
