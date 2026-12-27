"""Offline RAG ingestion, lifecycle, hybrid retrieval, and isolation tests."""

from __future__ import annotations

import json
from io import BytesIO
from uuid import UUID, uuid4

import pytest

from app.repositories.knowledge import InMemoryKnowledgeStore, QdrantKnowledgeStore
from app.services.knowledge_base import KnowledgeService
from app.services.knowledge_processing import decode_document, split_structure
from app.services.model_provider import EmbeddingResult, Usage


class FixtureEmbeddings:
    vocabulary = ("database", "pool", "payment", "memory", "inventory", "latency", "failure", "rollback")

    def embed(self, text: str, *, organization_id: UUID) -> EmbeddingResult:
        words = set(text.lower().split())
        return EmbeddingResult([float(word in words) for word in self.vocabulary], "fixture", Usage(0, 0, 0))


def make_service(store: InMemoryKnowledgeStore | QdrantKnowledgeStore | None = None) -> KnowledgeService:
    return KnowledgeService(store or InMemoryKnowledgeStore(), FixtureEmbeddings(), dimensions=8, chunk_words=64, chunk_overlap=8)


def test_decoding_validates_formats_hash_and_redaction() -> None:
    for name, data in (
        ("guide.md", b"# Guide\nDatabase password=secret123 failed."),
        ("guide.txt", b"Database failure."),
        ("incident.json", json.dumps({"title": "Incident", "password": "secret123", "root_cause": "database failure"}).encode()),
        ("runbook.yaml", b"title: Recovery\nroot_cause: database failure\n"),
    ):
        content, digest, metadata = decode_document(name, data)
        assert len(digest) == 64 and content and metadata["filename"] == name
        assert "secret123" not in content
    with pytest.raises(ValueError):
        decode_document("guide.exe", b"anything")
    with pytest.raises(ValueError):
        decode_document("guide.pdf", b"not a pdf")
    with pytest.raises(ValueError):
        decode_document("guide.pdf", b"%PDF-corrupt")
    with pytest.raises(ValueError):
        decode_document("runbook.yaml", b"first: &anchor attack\nsecond: *anchor\n")
    with pytest.raises(ValueError):
        decode_document("guide.md", b"x" * (5 * 1024 * 1024 + 1))


def test_text_pdf_is_extracted_without_disk_files() -> None:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 40 200 Td (Database pool failure) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    content, _, metadata = decode_document("guide.pdf", output.getvalue())
    assert "Database pool failure" in content
    assert metadata["pages"] == 1


def test_structural_chunking_preserves_headings_and_caps_size() -> None:
    parts = split_structure("# Recovery\n## Database\n" + " ".join(["pool"] * 140), max_words=64, overlap=8)
    assert len(parts) == 3
    assert all(heading == "Recovery > Database" and len(body.split()) <= 64 for heading, body in parts)
    assert parts[0][1].split()[-8:] == parts[1][1].split()[:8]


@pytest.mark.asyncio
async def test_optional_semantic_chunking_splits_topic_changes() -> None:
    org = uuid4()
    service = KnowledgeService(InMemoryKnowledgeStore(), FixtureEmbeddings(), dimensions=8, semantic_chunking=True)
    content = b"# Guide\n" + b"database " * 33 + b". " + b"payment " * 33 + b". " + b"memory " * 33 + b"."
    entry = await service.ingest_file(org, "topics", "topics.md", content, title="Topics", doc_type="runbook", service_names=("order",))
    assert entry.chunk_count == 3


@pytest.mark.asyncio
async def test_catalog_versions_duplicates_reindex_delete_and_tenants() -> None:
    org, other = uuid4(), uuid4()
    service = make_service()
    first = await service.ingest_file(org, "orders", "orders.md", b"# Database\nDatabase pool failure.", title="Orders", doc_type="runbook", service_names=("order",))
    assert first.status == "indexed" and first.chunk_count == 1
    with pytest.raises(ValueError, match="Duplicate"):
        await service.ingest_file(org, "copy", "copy.md", b"# Database\nDatabase pool failure.", title="Copy", doc_type="runbook", service_names=("order",))
    second = await service.ingest_file(org, "orders", "orders.md", b"# Recovery\nRollback database deployment.", title="Orders", doc_type="runbook", service_names=("order",), version="v2")
    assert second.version == "v2"
    assert (await service.get_document(org, "orders", "v1")).status == "indexed"
    assert (await service.get_document(other, "orders")) is None
    assert (await service.reindex_document(org, "orders")).chunk_count == 1
    assert len(service.store.list_chunks(org)) == 1
    assert not await service.delete_document(other, "orders")
    assert await service.delete_document(org, "orders")
    assert not await service.list_documents(org)
    assert not service.store.list_chunks(org)


@pytest.mark.asyncio
async def test_hybrid_keyword_filters_dedup_and_context_limit() -> None:
    org, other = uuid4(), uuid4()
    service = make_service()
    await service.ingest_file(org, "a", "a.md", b"# Recovery\nDatabase pool failure. Rollback safely.", title="A", doc_type="runbook", service_names=("order",), environment="production", incident_category="database")
    await service.ingest_file(org, "b", "b.md", b"# Recovery\nPayment latency failure.", title="B", doc_type="post_mortem", service_names=("payment",), environment="staging")
    await service.ingest_file(other, "secret", "secret.md", b"# Recovery\nDatabase pool failure.", title="Secret", doc_type="runbook", service_names=("order",))
    hits = await service.search_hybrid(org, "database pool", service_name="order", environment="production", doc_types=("runbook",), incident_category="database")
    assert [hit.chunk.document_id for hit in hits] == ["a"]
    assert hits[0].similarity_score > 0
    assert "secret" not in service.assemble_context(hits)
    assert not await service.search_hybrid(other, "payment", service_name="payment")
    assert len(service.assemble_context(await service.search_hybrid(org, "database", context_chars=500))) > 0


@pytest.mark.asyncio
async def test_golden_incident_queries_find_matching_runbooks_in_top_three() -> None:
    org = uuid4()
    service = make_service()
    cases = (
        ("database", "Database connection pool exhaustion recovery", "database pool exhaustion"),
        ("payment", "Payment authorization gateway failure recovery", "payment gateway authorization"),
        ("memory", "Memory exhaustion heap pressure recovery", "memory heap exhaustion"),
        ("inventory", "Inventory reservation inconsistency recovery", "inventory reservation inconsistency"),
        ("latency", "Latency spike from slow dependency recovery", "latency spike dependency"),
        ("rollback", "Rollback deployment after HTTP 500 errors", "rollback deployment HTTP 500"),
    )
    for document_id, content, _ in cases:
        await service.ingest_file(org, document_id, f"{document_id}.txt", content.encode(), title=document_id, doc_type="runbook", service_names=("order",))
    found = 0
    for document_id, _, query in cases:
        hits = await service.search_hybrid(org, query, limit=3)
        found += document_id in {hit.chunk.document_id for hit in hits}
    assert found / len(cases) > 0.85


@pytest.mark.asyncio
async def test_provider_failure_marks_status_and_does_not_index() -> None:
    class Broken(FixtureEmbeddings):
        def embed(self, text: str, *, organization_id: UUID) -> EmbeddingResult:
            raise TimeoutError("provider unavailable")

    org = uuid4()
    service = KnowledgeService(InMemoryKnowledgeStore(), Broken(), dimensions=8)
    with pytest.raises(TimeoutError):
        await service.ingest_file(org, "a", "a.txt", b"Database failure", title="A", doc_type="runbook", service_names=("order",))
    assert (await service.get_document(org, "a")).status == "failed"
    assert not service.store.list_chunks(org)


@pytest.mark.asyncio
async def test_local_qdrant_hybrid_delete_is_tenant_scoped() -> None:
    from qdrant_client import QdrantClient

    org, other = uuid4(), uuid4()
    store = QdrantKnowledgeStore(url="http://unused", dimensions=8, client=QdrantClient(":memory:"))
    service = make_service(store)
    await service.ingest_file(org, "a", "a.txt", b"Database pool failure", title="A", doc_type="runbook", service_names=("order",))
    await service.ingest_file(other, "a", "a.txt", b"Database pool failure", title="A", doc_type="runbook", service_names=("order",))
    assert len(await service.search_hybrid(org, "database pool")) == 1
    assert await service.delete_document(org, "a")
    assert not store.list_chunks(org)
    assert len(store.list_chunks(other)) == 1


@pytest.mark.asyncio
async def test_authenticated_upload_catalog_lifecycle_api() -> None:
    from httpx import ASGITransport, AsyncClient

    from app.api.v1.endpoints.knowledge_base import get_knowledge_service
    from app.dependencies.auth import get_current_user
    from app.main import app
    from app.models.user import User, UserRole

    user = User(id=uuid4(), organization_id=uuid4(), full_name="Tester", email="tester@example.test", password_hash="unused", role=UserRole.ADMIN)
    service = make_service()
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_knowledge_service] = lambda: service
    url = "/api/v1/knowledge-base"
    params = {"document_id": "orders", "filename": "orders.txt", "title": "Orders", "doc_type": "runbook", "service_name": "order"}
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            uploaded = await client.post(f"{url}/documents/upload", params=params, content=b"Database pool failure")
            assert uploaded.status_code == 201, uploaded.text
            assert uploaded.json()["status"] == "indexed"
            assert len((await client.get(f"{url}/documents")).json()) == 1
            assert (await client.get(f"{url}/documents/orders/status")).json()["chunk_count"] == 1
            assert (await client.post(f"{url}/documents/orders/reindex")).status_code == 200
            duplicate = await client.post(f"{url}/documents/upload", params={**params, "document_id": "copy"}, content=b"Database pool failure")
            assert duplicate.status_code == 409
            too_large = await client.post(f"{url}/documents/upload", params={**params, "document_id": "large"}, content=b"x" * (5 * 1024 * 1024 + 1))
            assert too_large.status_code == 413
            assert (await client.delete(f"{url}/documents/orders")).status_code == 204
            assert (await client.get(f"{url}/documents/orders")).status_code == 404
    finally:
        app.dependency_overrides.clear()
