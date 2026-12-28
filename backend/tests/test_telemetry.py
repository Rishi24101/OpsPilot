from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.exceptions import ExternalServiceError, NotFoundError
from app.schemas.telemetry import MetricName, ServiceIdentity, TimeWindow
from app.services.telemetry import MAX_RESPONSE, TelemetryStore


def identity() -> ServiceIdentity:
    return ServiceIdentity(
        id=uuid4(), organization_id=uuid4(), name="order", environment="development"
    )


def test_time_windows_are_timezone_aware_and_bounded() -> None:
    now = datetime.now(UTC)
    with pytest.raises(ValidationError):
        TimeWindow(start=now - timedelta(days=2), end=now)
    with pytest.raises(ValidationError):
        TimeWindow(start=now.replace(tzinfo=None), end=now)
    assert (TimeWindow.recent(5).end - TimeWindow.recent(5).start) < timedelta(minutes=6)


async def test_queries_are_fixed_and_fail_closed_for_another_organization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = identity()
    monkeypatch.setenv("TELEMETRY_ORGANIZATION_ID", str(service.organization_id))
    requested = []

    async def query(request: httpx.Request) -> httpx.Response:
        requested.append(request)
        statement = request.url.params["query"]
        assert f'opspilot_org_id="{service.organization_id}"' in statement
        assert 'service_name="order"' in statement
        assert 'deployment_environment_name="development"' in statement
        if request.url.path.endswith("query_range") and request.url.host == "prometheus":
            assert "histogram_quantile(0.95," in statement
            return httpx.Response(200, json={"data": {"result": [{"values": [[1, "0.25"]]}]}})
        return httpx.Response(200, json={"data": {"result": []}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(query)) as client:
        store = TelemetryStore(client, get_settings())
        window = TimeWindow.recent(5)
        assert (await store.metrics(service, MetricName.P95, window)).series[0].samples[
            0
        ].value == 0.25
        assert await store.logs(service, window, limit=1000) == []
        assert requested[-1].url.params["limit"] == "200"
        with pytest.raises(ValueError):
            await store.logs(service, window, limit=5, trace_id='"} {')
        with pytest.raises(NotFoundError):
            await store.logs(identity(), window, limit=10)
        assert len(requested) == 2


async def test_trace_requires_every_resource_to_match_the_trusted_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = identity()
    monkeypatch.setenv("TELEMETRY_ORGANIZATION_ID", str(service.organization_id))
    trace_id, span_id = uuid4().hex, uuid4().hex[:16]
    timestamp = int(datetime.now(UTC).timestamp() * 1e9)

    def resource(org: str) -> dict[str, object]:
        pairs = (
            ("opspilot.org_id", org),
            ("service.name", "order"),
            ("deployment.environment.name", "development"),
        )
        return {
            "attributes": [{"key": key, "value": {"stringValue": value}} for key, value in pairs]
        }

    batches = [
        {
            "resource": resource(str(service.organization_id)),
            "scopeSpans": [
                {
                    "spans": [
                        {
                            "spanId": span_id,
                            "traceId": trace_id,
                            "name": "POST /orders",
                            "startTimeUnixNano": str(timestamp),
                            "endTimeUnixNano": str(timestamp + 1_000_000),
                            "attributes": [
                                {"key": "http.route", "value": {"stringValue": "/orders"}},
                                {
                                    "key": "http.request.header.authorization",
                                    "value": {"stringValue": uuid4().hex},
                                },
                            ],
                        }
                    ]
                }
            ],
        }
    ]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json={"batches": batches}))
    ) as client:
        store = TelemetryStore(client, get_settings())
        span = (await store.trace(service, trace_id, TimeWindow.recent(5))).spans[0]
        assert span.attributes == {"http.route": "/orders"} and span.duration_ms == 1
        batches.append({"resource": resource(str(uuid4()))})
        with pytest.raises(NotFoundError):
            await store.trace(service, trace_id, TimeWindow.recent(5))


async def test_query_rejects_oversized_store_response(monkeypatch: pytest.MonkeyPatch) -> None:
    service = identity()
    monkeypatch.setenv("TELEMETRY_ORGANIZATION_ID", str(service.organization_id))
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, content=b" " * (MAX_RESPONSE + 1))
        )
    ) as client:
        with pytest.raises(ExternalServiceError, match="size limit"):
            await TelemetryStore(client, get_settings()).logs(
                service, TimeWindow.recent(5), limit=10
            )


async def test_tempo_search_uses_bounded_tenant_traceql(monkeypatch: pytest.MonkeyPatch) -> None:
    service = identity()
    monkeypatch.setenv("TELEMETRY_ORGANIZATION_ID", str(service.organization_id))
    trace_id = uuid4().hex

    def query(request: httpx.Request) -> httpx.Response:
        expression = request.url.params["q"]
        assert f'resource."opspilot.org_id" = "{service.organization_id}"' in expression
        assert 'resource.service.name = "order"' in expression
        assert request.url.params["limit"] == "5"
        return httpx.Response(200, json={"traces": [{"traceID": trace_id}, {"traceID": "invalid"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(query)) as client:
        found = await TelemetryStore(client, get_settings()).search_trace_ids(
            service, TimeWindow.recent(5)
        )
        assert found == [trace_id]
