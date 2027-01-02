"""Metric formulas and split integrity independent of external providers."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings, get_settings
from app.demo.runtime import DemoEmbeddingProvider
from app.evaluation.metrics import retrieval_scores
from app.main import create_application
from app.middleware.correlation import safe_request_id
from app.repositories.knowledge import InMemoryKnowledgeStore
from app.services.investigations import Evidence, Hypothesis, RCAReport
from app.services.knowledge_base import KnowledgeService
from app.services.rca_engine import rank_investigation
from app.services.remediation import ActionType, recommend_action


def test_retrieval_scores_known_ranking() -> None:
    result = retrieval_scores(["noise", "target", "target"], {"target"}, 3)
    assert result["precision_at_k"] == pytest.approx(1 / 3)
    assert result["recall_at_k"] == 1
    assert result["mrr"] == .5
    assert result["ndcg"] == pytest.approx(1 / 1.584962500721156)
    assert result["context_relevance"] == .5


def test_retrieval_scores_reject_empty_ground_truth() -> None:
    with pytest.raises(ValueError):
        retrieval_scores([], set(), 3)


def test_evaluation_splits_are_distinct_and_complete() -> None:
    root = Path(__file__).resolve().parents[2] / "docs" / "evaluation"
    development = json.loads((root / "development.json").read_text(encoding="utf-8"))
    evaluation = json.loads((root / "evaluation.json").read_text(encoding="utf-8"))
    assert development["split"] == "development"
    assert evaluation["split"] == "evaluation"
    assert {item["id"] for item in development["cases"]}.isdisjoint(
        {item["id"] for item in evaluation["cases"]}
    )
    required = {"id", "scenario", "query", "description", "observation", "expected_root_cause",
                "relevant_evidence", "relevant_documents", "expected_remediation"}
    assert all(required <= item.keys() for item in development["cases"] + evaluation["cases"])


def test_caller_supplied_correlation_id_is_bounded() -> None:
    assert safe_request_id("valid.id-1") == "valid.id-1"
    assert safe_request_id("x" * 129) != "x" * 129
    assert safe_request_id("bad\nheader") != "bad\nheader"


@pytest.mark.asyncio
async def test_keyword_search_is_tenant_scoped_and_filters_service() -> None:
    service = KnowledgeService(InMemoryKnowledgeStore(), DemoEmbeddingProvider(), dimensions=64)
    first, second = uuid4(), uuid4()
    await service.ingest_file(first, "private", "private.md", b"# Payments\nAuthorization gateway failure.",
                              title="Payments", doc_type="runbook", service_names=("payment",))
    assert [hit.chunk.document_id for hit in await service.search_keyword(first, "gateway authorization", service_name="payment")] == ["private"]
    assert await service.search_keyword(second, "gateway authorization") == []
    assert await service.search_keyword(first, "gateway authorization", service_name="order") == []


@pytest.mark.asyncio
async def test_demo_upload_rejects_oversize_body_without_indexing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "demo")
    get_settings.cache_clear()
    try:
        app = create_application()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            login = await client.post("/api/v1/auth/login", json={"email": "lead@demo.local", "password": "demo", "role": "SRE_LEAD"})
            token = login.json()["access_token"]
            response = await client.post(
                "/api/v1/knowledge-base/documents/upload?document_id=too-large&filename=large.txt&title=Large&doc_type=runbook&service_name=payment",
                headers={"Authorization": f"Bearer {token}"}, content=b"a" * (5 * 1024 * 1024 + 1),
            )
            assert response.status_code == 413
            assert "too-large" not in app.state.demo_runtime.documents
    finally:
        get_settings.cache_clear()


def test_production_rejects_example_jwt_secret() -> None:
    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        Settings(APP_ENV="production", DATABASE_URL="postgresql+asyncpg://u:p@localhost/db",
                 JWT_SECRET_KEY="CHANGE_ME_" + "x" * 32)


def test_service_name_alone_does_not_become_inventory_root_cause() -> None:
    at = datetime.now(UTC)
    evidence = [Evidence(evidence_id="log", source="LOKI", summary="OutOfMemoryError on inventory worker; memory saturation",
                         observed_at=at, confidence=.9)]
    report = RCAReport(status="PROVISIONAL", hypotheses=[Hypothesis(
        description="Resource saturation or memory pressure", supporting_evidence_ids=["log"], confidence=.8)])
    ranked = rank_investigation(incident_id=uuid4(), investigation_id=uuid4(), primary_service="inventory",
                                incident_at=at, evidence=evidence, report=report, findings=[], edges=[])
    assert ranked.hypotheses[0].description == "Resource saturation or memory pressure"
    assert all(item.description != "Inventory reservation inconsistency" for item in ranked.hypotheses)
    assert recommend_action(ranked.hypotheses[0])[0] == ActionType.ADJUST_SIMULATED_CAPACITY
