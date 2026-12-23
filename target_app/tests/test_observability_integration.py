"""End-to-end tests with the isolated three-stack Phase 03 deployment."""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(os.getenv("OBS_TEST_LIVE") != "1", reason="requires Phase 03 Compose stack"),
]
ROOT = Path(__file__).resolve().parents[2]


async def poll(
    request: Callable[[], Awaitable[httpx.Response]], ready: Callable[[Any], bool]
) -> Any:
    async with asyncio.timeout(45):
        while True:
            response = await request()
            if response.is_success:
                body = response.json()
                if ready(body):
                    return body
            elif response.status_code not in {404, 502, 503}:
                response.raise_for_status()
            await asyncio.sleep(0.6)


def compose(action: str) -> None:
    project = os.environ["OBS_TEST_COMPOSE_PROJECT"]
    if not project.startswith("opspilot-phase03-"):
        raise ValueError("Use an isolated Phase 03 project for Collector recovery testing.")
    readiness = ["--wait", "--wait-timeout", "25"] if action == "start" else []
    subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            os.environ["OBS_TEST_ENV_FILE"],
            "-f",
            "docker-compose.observability.yml",
            "-p",
            project,
            action,
            *readiness,
            "collector",
        ],
        check=True,
        cwd=ROOT,
        capture_output=True,
        timeout=40,
    )


def ingest_probe(probe: str) -> None:
    project = os.environ["OBS_TEST_TARGET_PROJECT"]
    if not project.startswith("opspilot-phase03-"):
        raise ValueError("Use an isolated Phase 03 target project.")
    script = """
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
import httpx

probe = sys.argv[1]
with httpx.Client(trust_env=False, timeout=4.0) as client:
    endpoint = os.environ["TARGET_OTLP_ENDPOINT"] + "/v1/logs"
    auth = {"Authorization": "Bearer " + os.environ["TARGET_OTLP_TOKEN"]}
    assert client.post(endpoint, json={}).status_code == 401
    assert client.post("http://collector:4318/v1/logs", headers=auth, json={}).status_code == 401
    body = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "severity": "INFO", "service": "product", "environment": "development",
        "request_id": probe, "trace_id": None, "span_id": None, "route": "/probe",
        "operation": "probe", "status_code": 200, "error_type": None,
        "deployment_version": "test-probe", "duration_ms": 0.0,
        "synthetic_email": "redact-me@example.test",
    }
    original_identity = {
        "service.name": "user", "deployment.environment.name": "unmapped",
        "opspilot.org_id": str(uuid.uuid4()),
    }
    envelope = {"resourceLogs": [{
        "resource": {"attributes": [
            {"key": key, "value": {"stringValue": value}} for key, value in original_identity.items()
        ]},
        "scopeLogs": [{"logRecords": [{
            "timeUnixNano": str(time.time_ns()), "severityText": "INFO",
            "body": {"stringValue": json.dumps(body)},
        }]}],
    }]}
    assert client.post(endpoint, headers=auth, json=envelope).status_code == 200
"""
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            "docker-compose.target.yml",
            "-f",
            "docker-compose.target-telemetry.yml",
            "-p",
            project,
            "exec",
            "-T",
            "product",
            "python",
            "-c",
            script,
            probe,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert result.returncode == 0, "The Collector authentication or ingestion check failed."


def target(service: str) -> str:
    ports = {"user": 8080, "product": 8081, "order": 8082, "payment": 8083}
    return (
        f"http://127.0.0.1:{int(os.getenv(f'TARGET_{service.upper()}_PORT', str(ports[service])))}"
    )


def core() -> str:
    return f"http://127.0.0.1:{int(os.getenv('API_PORT', '8000'))}/api/v1/telemetry"


def auth(other: bool = False) -> dict[str, str]:
    token = os.environ["OBS_TEST_OTHER_TOKEN" if other else "OBS_TEST_CORE_TOKEN"]
    return {"Authorization": f"Bearer {token}"}


async def enroll(client: httpx.AsyncClient, service: str) -> str:
    response = await client.put(core() + f"/services/by-name/{service}", headers=auth())
    return str(response.raise_for_status().json()["id"])


async def test_checkout_telemetry_and_tenant_scope() -> None:
    grafana = f"http://127.0.0.1:{int(os.getenv('OBS_GRAFANA_PORT', '3000'))}"
    grafana_auth = ("admin", os.environ["OBS_GRAFANA_PASSWORD"])
    async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
        for dashboard in ("opspilot-signals", "opspilot-saturation"):
            response = await client.get(
                f"{grafana}/api/dashboards/uid/{dashboard}", auth=grafana_auth
            )
            assert response.raise_for_status().json()["dashboard"]["panels"]
        order_id = await enroll(client, "order")
        product_id = await enroll(client, "product")
        await enroll(client, "user")
        await enroll(client, "payment")
        order_api = f"{core()}/services/{order_id}"
        product_api = f"{core()}/services/{product_id}"
        assert (await client.get(order_api + "/logs", headers=auth(other=True))).status_code == 404
        assert (await client.get(order_api + "/logs")).status_code == 401

        customer = await client.post(
            target("user") + "/customers",
            json={
                "email": f"telemetry-{uuid4().hex}@example.test",
                "display_name": "QA Shopper",
            },
        )
        customer_id = customer.raise_for_status().json()["id"]

        async def submit(payment_method: str) -> tuple[str, str]:
            key, trace_id = str(uuid4()), uuid4().hex
            order = await client.post(
                target("order") + "/orders",
                headers={"Idempotency-Key": key, "traceparent": f"00-{trace_id}-{'a' * 16}-01"},
                json={
                    "customer_id": customer_id,
                    "payment_method": payment_method,
                    "items": [{"sku": "keyboard", "quantity": 1}, {"sku": "mouse", "quantity": 1}],
                },
            )
            assert order.status_code == 202
            return key, trace_id

        normal_key, normal = await submit("demo-approved")
        await poll(
            lambda: client.get(target("order") + f"/orders/{normal_key}"),
            lambda report: report["state"] == "CONFIRMED",
        )
        control_headers = {"Authorization": "Bearer " + os.environ["TARGET_FAULT_TOKEN"]}
        control = target("product") + "/_control/scenarios"
        scenario = await client.post(
            control, headers=control_headers, json={"kind": "http_500", "duration_seconds": 25}
        )
        scenario_id = scenario.raise_for_status().json()["id"]
        try:
            failed_key, failed = await submit("demo-declined")
            await poll(
                lambda: client.get(
                    product_api + "/logs", headers=auth(), params={"trace_id": failed}
                ),
                lambda logs: any(log["status_code"] == 500 for log in logs),
            )
        finally:
            assert (
                await client.delete(f"{control}/{scenario_id}", headers=control_headers)
            ).status_code == 204
        report = await poll(
            lambda: client.get(target("order") + f"/orders/{failed_key}"),
            lambda body: body["state"] == "REJECTED",
        )
        assert report["error_code"] == "payment_declined"

        for trace_id in (normal, failed):
            recorded = await poll(
                lambda: client.get(order_api + f"/traces/{trace_id}", headers=auth()),
                lambda body: {span["service"] for span in body["spans"]}
                == {"order", "user", "product", "payment"},
            )
            span_ids = {span["span_id"] for span in recorded["spans"]}
            assert any(
                span["parent_span_id"] in span_ids
                for span in recorded["spans"]
                if span["service"] == "payment"
            )
            logs = await poll(
                lambda: client.get(
                    order_api + "/logs", headers=auth(), params={"trace_id": trace_id}
                ),
                bool,
            )
            assert all(log["trace_id"] == trace_id and log["span_id"] in span_ids for log in logs)
        await poll(
            lambda: client.get(product_api + "/errors", headers=auth()),
            lambda summary: summary["scanned_errors"] >= 1,
        )
        for metric in ("requests", "p95", "p99", "cpu", "memory", "database_utilization"):
            await poll(
                lambda: client.get(
                    product_api + "/metrics", headers=auth(), params={"metric": metric}
                ),
                lambda result: any(
                    point["value"] is not None
                    for series in result["series"]
                    for point in series["samples"]
                ),
            )
        await poll(
            lambda: client.get(
                f"{grafana}/api/datasources/proxy/uid/opspilot-prom/api/v1/query",
                params={"query": 'opspilot_http_request_errors_total{service_name="product"}'},
                auth=grafana_auth,
            ),
            lambda result: bool(result["data"]["result"]),
        )
        task = await client.post(order_api + "/deployments/sync", headers=auth())
        assert task.status_code == 202
        events = await poll(lambda: client.get(order_api + "/deployments", headers=auth()), bool)
        assert all(event["service_id"] == order_id and event["version"] for event in events)


async def test_collector_interruption_and_recovery() -> None:
    async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
        product_id = await enroll(client, "product")
        await asyncio.to_thread(compose, "stop")
        try:
            assert (await client.get(target("product") + "/products")).status_code == 200
        finally:
            await asyncio.to_thread(compose, "start")
        trace_id = uuid4().hex

        async def verify_new_traffic() -> httpx.Response:
            response = await client.get(
                target("product") + "/products",
                headers={"traceparent": f"00-{trace_id}-{'b' * 16}-01"},
            )
            assert response.status_code == 200
            return await client.get(
                f"{core()}/services/{product_id}/logs",
                headers=auth(),
                params={"trace_id": trace_id},
            )

        await poll(verify_new_traffic, bool)


async def test_collector_authentication_trusted_identity_and_redaction() -> None:
    probe = f"probe-{uuid4().hex}"
    await asyncio.to_thread(ingest_probe, probe)
    grafana = f"http://127.0.0.1:{int(os.getenv('OBS_GRAFANA_PORT', '3000'))}"
    grafana_auth = ("admin", os.environ["OBS_GRAFANA_PASSWORD"])
    async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
        product = await enroll(client, "product")
        await poll(
            lambda: client.get(f"{core()}/services/{product}/logs", headers=auth()),
            lambda logs: any(log["request_id"] == probe for log in logs),
        )
        raw = await poll(
            lambda: client.get(
                grafana + "/api/datasources/proxy/uid/opspilot-loki/loki/api/v1/query_range",
                params={"query": f'{{service_name="product"}} |= "{probe}"'},
                auth=grafana_auth,
            ),
            lambda logs: bool(logs["data"]["result"]),
        )
        lines = [value[1] for result in raw["data"]["result"] for value in result["values"]]
        assert any("[REDACTED]" in line for line in lines)
        assert all("redact-me@example.test" not in line for line in lines)
