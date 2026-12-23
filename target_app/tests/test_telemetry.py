import json
from uuid import uuid4

import httpx
import pytest
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from target_app.common import create_app, dependency
from target_app.telemetry import Telemetry


@pytest.mark.asyncio
async def test_telemetry_uses_safe_route_attributes_and_correlates_all_signals() -> None:
    spans = InMemorySpanExporter()
    tracer = TracerProvider()
    tracer.add_span_processor(SimpleSpanProcessor(spans))
    logs = InMemoryLogExporter()  # type: ignore[no-untyped-call]
    logger = LoggerProvider()
    logger.add_log_record_processor(SimpleLogRecordProcessor(logs))
    metric_reader = InMemoryMetricReader()
    meter = MeterProvider(metric_readers=[metric_reader])
    app = create_app("order")
    app.state.telemetry = Telemetry(tracer, meter, logger)
    trace_id, parent = uuid4().hex, uuid4().hex[:16]
    credential = uuid4().hex
    private_path = uuid4().hex

    @app.post("/orders/{identifier}")
    async def begin(identifier: str) -> dict[str, int]:
        reply = await dependency(app, "user", "GET", f"/customers/{identifier}/exists")
        return {"status": reply.status_code}

    async def downstream(request: httpx.Request) -> httpx.Response:
        assert request.headers["traceparent"].split("-")[1] == trace_id
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(downstream)) as client:
        app.state.http = client
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as ingress:
            response = await ingress.post(
                f"/orders/{private_path}?contact=customer@example.test",
                json={"private": credential},
                headers={
                    "traceparent": f"00-{trace_id}-{parent}-01",
                    "Authorization": f"Bearer {credential}",
                },
            )
            assert response.status_code == 200
    client_span, server_span = spans.get_finished_spans()
    assert client_span.kind == SpanKind.CLIENT and server_span.kind == SpanKind.SERVER
    assert server_span.parent and server_span.parent.span_id == int(parent, 16)
    assert client_span.parent == server_span.context
    assert server_span.attributes and server_span.attributes["http.route"] == "/orders/{identifier}"
    record = logs.get_finished_logs()[0].log_record
    assert isinstance(record.body, str)
    assert isinstance(record.trace_flags, int)
    line = json.loads(record.body)
    assert line["trace_id"] == trace_id and line["severity"] == "INFO"
    assert server_span.context and record.span_id == server_span.context.span_id
    assert str(record.span_id) not in str(server_span.attributes)
    emitted = str(record.body) + str(server_span.attributes) + str(client_span.attributes)
    assert not any(
        value in emitted for value in (credential, private_path, "customer@example.test")
    )
    data = metric_reader.get_metrics_data()
    assert data is not None
    metrics = {
        entry.name: entry
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for entry in scope.metrics
    }
    assert (
        metrics["opspilot_http_requests"].data.data_points[0].attributes["route"]
        == "/orders/{identifier}"
    )
    assert "opspilot_dependency_duration" in metrics
    app.state.telemetry.shutdown()
