"""No-Docker integration tests across telemetry, investigation, RCA and recovery."""

from __future__ import annotations

from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import Settings, get_settings
from app.main import create_application


@pytest.fixture
def demo_app(monkeypatch):
    monkeypatch.setenv("APP_ENV", "demo")
    monkeypatch.setenv("OPSPILOT_DEBUG", "false")
    get_settings.cache_clear()
    app = create_application()
    yield app
    get_settings.cache_clear()


async def login(client: httpx.AsyncClient, role: str) -> dict:
    response = await client.post("/api/v1/auth/login", json={"email": f"{role.lower()}@demo.local", "password": "demo", "role": role})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.mark.asyncio
async def test_complete_demo_pipeline(demo_app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=demo_app), base_url="http://test") as client:
        lead = await login(client, "SRE_LEAD")
        readiness = await client.get("/health/ready")
        assert readiness.status_code == 200 and readiness.json()["ready"] is True
        operator = await login(client, "OPERATOR")
        injected = await client.post("/api/v1/demo/scenarios/payment_failure/inject", headers=lead,
                                     json={"idempotency_key": "payment-1"})
        assert injected.status_code == 201, injected.text
        incident_id = injected.json()["incident_id"]
        repeated = await client.post("/api/v1/demo/scenarios/payment_failure/inject", headers=lead,
                                     json={"idempotency_key": "payment-1"})
        assert repeated.json()["incident_id"] == incident_id
        assert repeated.json()["correlation_id"] == injected.json()["correlation_id"]
        conflicting = await client.post("/api/v1/demo/scenarios/memory_saturation/inject", headers=lead,
                                        json={"idempotency_key": "payment-1"})
        assert conflicting.status_code == 409
        events = (await client.get(f"/api/v1/incidents/{incident_id}/history", headers=lead)).json()
        assert [item["kind"] for item in events[:4]] == ["failure_injected", "telemetry_observed", "anomaly_detected", "incident_created"]
        assert len({item["detail"]["correlation_id"] for item in events[:4]}) == 1
        service_id = injected.json()["incident"]["service_id"]
        logs = (await client.get(f"/api/v1/telemetry/services/{service_id}/logs", headers=lead)).json()
        assert logs[0]["error_type"] == "PaymentGatewayError"
        anomalies = (await client.get(f"/api/v1/anomalies/services/{service_id}/events", headers=lead)).json()
        assert anomalies[0]["signals"]["error_rate"] > .5
        run = await client.post(f"/api/v1/incidents/{incident_id}/investigations", headers=lead)
        assert run.status_code == 202, run.text
        run_id = run.json()["run_id"]
        evidence = (await client.get(f"/api/v1/incidents/{incident_id}/investigations/{run_id}/evidence", headers=lead)).json()
        assert len(evidence["evidence"]) >= 3 and evidence["knowledge_references"]
        rca = (await client.get(f"/api/v1/incidents/{incident_id}/rca", headers=lead)).json()
        assert rca["hypotheses"] and rca["epistemic_status"] == "PROVISIONAL"
        proposal = await client.post(f"/api/v1/incidents/{incident_id}/remediation/plans", headers=lead,
            json={"investigation_id": run_id, "hypothesis_id": rca["hypotheses"][0]["hypothesis_id"], "idempotency_key": "plan-1"})
        assert proposal.status_code == 201, proposal.text
        plan = proposal.json()
        path = f"/api/v1/incidents/{incident_id}/remediation/plans/{plan['id']}"
        assert (await client.post(f"{path}/request-approval", headers=lead)).status_code == 200
        assert (await client.post(f"{path}/approve", headers=lead, json={"plan_hash": plan["plan_hash"]})).status_code == 409
        approved = await client.post(f"{path}/approve", headers=operator, json={"plan_hash": plan["plan_hash"]})
        assert approved.status_code == 403
        admin = await login(client, "ADMIN")
        approved = await client.post(f"{path}/approve", headers=admin, json={"plan_hash": plan["plan_hash"]})
        assert approved.status_code == 200, approved.text
        executed = await client.post(f"{path}/execute", headers=operator, json={"plan_hash": plan["plan_hash"]})
        assert executed.status_code == 200, executed.text
        assert executed.json()["verification"]["status"] == "recovered"
        assert (await client.get(f"/api/v1/incidents/{incident_id}", headers=lead)).json()["status"] == "RESOLVED"
        report = (await client.get(f"/api/v1/incidents/{incident_id}/report", headers=lead)).json()
        assert report["recovery_verification"][0]["result"]["status"] == "recovered"
        assert report["knowledge_references"] and report["executed_actions"]


@pytest.mark.asyncio
async def test_scenarios_partial_failures_and_restart(demo_app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=demo_app), base_url="http://test") as client:
        lead = await login(client, "SRE_LEAD")
        scenarios = (await client.get("/api/v1/demo/scenarios", headers=lead)).json()
        assert len(scenarios) == 8
        for scenario in scenarios:
            response = await client.post(f"/api/v1/demo/scenarios/{scenario['key']}/inject", headers=lead,
                                         json={"idempotency_key": scenario["key"]})
            assert response.status_code == 201, response.text
            assert response.json()["incident"]["service_id"]
        outage = await client.post("/api/v1/demo/scenarios/dependency_timeout/inject", headers=lead,
            json={"idempotency_key": "outage", "omit_traces": True, "provider_outage": True})
        incident_id = outage.json()["incident_id"]
        run = (await client.post(f"/api/v1/incidents/{incident_id}/investigations", headers=lead)).json()
        assert run["status"] == "inconclusive"
        details = (await client.get(f"/api/v1/incidents/{incident_id}/investigations/{run['run_id']}", headers=lead)).json()
        assert details["error_summary"] and details["evidence_count"] == 3
        outage_rca = (await client.get(f"/api/v1/incidents/{incident_id}/rca", headers=lead)).json()
        blocked = await client.post(f"/api/v1/incidents/{incident_id}/remediation/plans", headers=lead,
            json={"investigation_id": run["run_id"], "hypothesis_id": outage_rca["hypotheses"][0]["hypothesis_id"],
                  "idempotency_key": "outage-plan"})
        assert blocked.status_code == 409
    restarted = create_application()
    assert restarted.state.demo_runtime.incidents == {}


@pytest.mark.asyncio
async def test_rejected_plan_cannot_execute(demo_app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=demo_app), base_url="http://test") as client:
        operator = await login(client, "OPERATOR")
        lead = await login(client, "SRE_LEAD")
        injected = await client.post("/api/v1/demo/scenarios/database_connections/inject", headers=operator,
                                     json={"idempotency_key": "rejection"})
        incident_id = injected.json()["incident_id"]
        run_id = (await client.post(f"/api/v1/incidents/{incident_id}/investigations", headers=operator)).json()["run_id"]
        hypothesis_id = (await client.get(f"/api/v1/incidents/{incident_id}/rca", headers=operator)).json()["hypotheses"][0]["hypothesis_id"]
        proposal = await client.post(f"/api/v1/incidents/{incident_id}/remediation/plans", headers=operator,
            json={"investigation_id": run_id, "hypothesis_id": hypothesis_id, "idempotency_key": "rejected-plan"})
        plan = proposal.json()
        path = f"/api/v1/incidents/{incident_id}/remediation/plans/{plan['id']}"
        assert (await client.post(f"{path}/request-approval", headers=operator)).status_code == 200
        rejected = await client.post(f"{path}/reject", headers=lead, json={"reason": "Runbook prerequisite not met"})
        assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
        assert (await client.post(f"{path}/execute", headers=operator,
                                  json={"plan_hash": plan["plan_hash"]})).status_code == 409
        assert (await client.get(f"/api/v1/incidents/{incident_id}", headers=operator)).json()["status"] != "RESOLVED"


def test_production_integration_configuration_is_explicit():
    base = {"APP_ENV": "production", "DATABASE_URL": "postgresql+asyncpg://u:p@localhost/db",
            "JWT_SECRET_KEY": "x" * 40}
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        Settings(**base).validate_runtime_integrations()
    settings = Settings(**base, OPENAI_API_KEY=SecretStr("test-only"), TELEMETRY_ORGANIZATION_ID=uuid4(),
                        REDIS_URL="redis://localhost:6379/0", QDRANT_URL="http://localhost:6333")
    settings.validate_runtime_integrations()


@pytest.mark.asyncio
async def test_demo_knowledge_routes_use_hybrid_index(demo_app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=demo_app), base_url="http://test") as client:
        lead = await login(client, "SRE_LEAD")
        viewer = await login(client, "VIEWER")
        path = "/api/v1/knowledge-base/documents/upload?document_id=cache-guide&filename=cache.md&title=Gateway%20cache%20overflow&doc_type=runbook&service_name=payment"
        content = b"# Gateway cache overflow\nClear stale cache entries after approval."
        assert (await client.post(path, headers=viewer, content=content)).status_code == 403
        uploaded = await client.post(path, headers=lead, content=content)
        assert uploaded.status_code == 201, uploaded.text
        assert uploaded.json()["content_hash"]
        search = await client.post("/api/v1/knowledge-base/search", headers=lead,
                                   json={"query": "Gateway cache overflow", "service_name": "payment"})
        assert search.status_code == 200
        assert any(hit["document_id"] == "cache-guide" for hit in search.json()["results"])
        assert (await client.delete("/api/v1/knowledge-base/documents/cache-guide", headers=lead)).status_code == 204
        deleted_search = await client.post("/api/v1/knowledge-base/search", headers=lead,
                                           json={"query": "Gateway cache overflow", "service_name": "payment"})
        assert all(hit["document_id"] != "cache-guide" for hit in deleted_search.json()["results"])
