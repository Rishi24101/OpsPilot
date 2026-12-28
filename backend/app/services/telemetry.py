"""Tenant-scoped telemetry queries with a fixed catalogue of query templates."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import math
import re
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.core.exceptions import ExternalServiceError, NotFoundError
from app.schemas.telemetry import (
    ErrorSummary,
    MetricName,
    MetricResult,
    MetricSample,
    MetricSeries,
    ServiceHealth,
    ServiceIdentity,
    SpanSummary,
    TelemetryLog,
    TimeWindow,
    TraceResult,
)

SERVICES = {"user", "product", "order", "payment"}
MAX_RESPONSE = 2 * 1024 * 1024
MAX_LOGS = 200
SPAN_NAME = re.compile(r"[A-Za-z0-9 _/<>{}.-]{1,120}")
SPAN_ATTRIBUTES = {
    "http.route",
    "http.request.method",
    "http.response.status_code",
    "server.address",
    "db.system.name",
}


def organization_scope(organization_id: UUID, settings: Settings | None = None) -> None:
    configured = (settings or get_settings()).TELEMETRY_ORGANIZATION_ID
    if configured is None or configured != organization_id:
        raise NotFoundError("Telemetry service was not found.")


def selector(identity: ServiceIdentity) -> str:
    # Values come from a UUID and two closed schema enums, never raw query input.
    return (
        f'{{opspilot_org_id="{identity.organization_id}",'
        f'service_name="{identity.name}",deployment_environment_name="{identity.environment}"}}'
    )


def expression(metric: MetricName, labels: str) -> str:
    requests = f"sum(rate(opspilot_http_requests_total{labels}[1m]))"
    errors = f"sum(rate(opspilot_http_request_errors_total{labels}[1m]))"
    if metric in {MetricName.P50, MetricName.P95, MetricName.P99}:
        quantile = {MetricName.P50: 0.5, MetricName.P95: 0.95, MetricName.P99: 0.99}[metric]
        return (
            f"histogram_quantile({quantile}, sum by (le) "
            f"(rate(opspilot_http_request_duration_seconds_bucket{labels}[1m])))"
        )
    if metric == MetricName.DEPENDENCY_P95:
        return (
            "histogram_quantile(0.95, sum by (le, dependency) "
            f"(rate(opspilot_dependency_duration_seconds_bucket{labels}[1m])))"
        )
    return {
        MetricName.REQUESTS: f"sum(opspilot_http_requests_total{labels})",
        MetricName.THROUGHPUT: requests,
        MetricName.ERRORS: f"sum(opspilot_http_request_errors_total{labels}) or 0 * ({requests})",
        MetricName.ERROR_RATE: f"(({errors}) or 0 * ({requests})) / ({requests})",
        MetricName.CPU: f"max(opspilot_process_cpu_utilization{labels})",
        MetricName.MEMORY: f"sum(opspilot_process_memory_bytes{labels})",
        MetricName.DATABASE_UTILIZATION: (
            f"sum(opspilot_db_connections_in_use{labels}) / sum(opspilot_db_connections_capacity{labels})"
        ),
        MetricName.ACTIVE_REQUESTS: f"sum(opspilot_http_active_requests{labels})",
        MetricName.ORDER_FAILURES: f"sum(opspilot_order_failures_total{labels})",
        MetricName.PAYMENT_FAILURES: f"sum(opspilot_payment_failures_total{labels})",
    }[metric]


def bounded_id(value: object, size: int) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if re.fullmatch(f"[0-9a-f]{{{size * 2}}}", value):
        return value
    try:
        decoded = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        return None
    return decoded.hex() if len(decoded) == size else None


def attributes(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        item["key"]: next(iter(item["value"].values()), None)
        for item in items
        if isinstance(item.get("key"), str) and isinstance(item.get("value"), dict)
    }


def finite(value: object) -> float | None:
    if not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


class TelemetryStore:
    def __init__(self, client: httpx.AsyncClient, settings: Settings) -> None:
        self.client = client
        self.settings = settings

    async def _prometheus_range(
        self, expression: str, start: datetime, end: datetime, step: int
    ) -> dict[str, Any]:
        """Execute a code-owned expression. It is only called by typed template interfaces."""
        return await self._json(
            self.settings.TELEMETRY_PROMETHEUS_URL,
            "/api/v1/query_range",
            {
                "query": expression,
                "start": start.timestamp(),
                "end": end.timestamp(),
                "step": step,
                "timeout": "3s",
            },
        )

    async def _json(
        self, base: str, path: str, params: dict[str, str | int | float], *, missing: bool = False
    ) -> dict[str, Any]:
        body = bytearray()
        try:
            async with (
                asyncio.timeout(6),
                self.client.stream("GET", f"{base.rstrip('/')}{path}", params=params) as response,
            ):
                if missing and response.status_code == 404:
                    raise NotFoundError("Trace was not found.")
                response.raise_for_status()
                async for part in response.aiter_bytes():
                    if len(body) + len(part) > MAX_RESPONSE:
                        raise ExternalServiceError("Telemetry response exceeded the size limit.")
                    body.extend(part)
            decoded = json.loads(body)
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            raise ExternalServiceError("Unable to query the telemetry store.") from exc
        if not isinstance(decoded, dict):
            raise ExternalServiceError("The telemetry store returned an unexpected response.")
        return decoded

    async def logs(
        self,
        service: ServiceIdentity,
        window: TimeWindow,
        *,
        limit: int,
        trace_id: str | None = None,
        mode: str = "",
    ) -> list[TelemetryLog]:
        organization_scope(service.organization_id, self.settings)
        limit = max(1, min(limit, MAX_LOGS))
        query = selector(service)
        if trace_id is not None:
            if not re.fullmatch(r"[0-9a-f]{32}", trace_id):
                raise ValueError("Invalid trace ID.")
            query += f' | json | trace_id = "{trace_id}"'
        if mode == "errors":
            query += ' | json | severity = "ERROR"'
        if mode == "deployments":
            query += ' | json | operation = "deployment_started"'
        response = await self._json(
            self.settings.TELEMETRY_LOKI_URL,
            "/loki/api/v1/query_range",
            {
                "query": query,
                "start": str(int(window.start.timestamp() * 1e9)),
                "end": str(int(window.end.timestamp() * 1e9)),
                "direction": "backward",
                "limit": limit,
            },
        )
        entries = []
        for stream in response.get("data", {}).get("result", []):
            labels = stream.get("stream", {})
            if (
                labels.get("opspilot_org_id") != str(service.organization_id)
                or labels.get("service_name") != service.name
                or labels.get("deployment_environment_name") != service.environment
            ):
                continue
            for value in stream.get("values", []):
                try:
                    item = TelemetryLog.model_validate_json(value[1])
                except (ValidationError, IndexError, TypeError):
                    continue
                if item.service == service.name and item.environment == service.environment:
                    entries.append(item)
        return sorted(entries, key=lambda entry: entry.timestamp, reverse=True)[:limit]

    async def metrics(
        self, service: ServiceIdentity, metric: MetricName, window: TimeWindow
    ) -> MetricResult:
        organization_scope(service.organization_id, self.settings)
        step = max(5, math.ceil((window.end - window.start).total_seconds() / 240))
        data = await self._prometheus_range(
            expression(metric, selector(service)), window.start, window.end, step
        )
        series = [
            MetricSeries(
                dependency=row.get("metric", {}).get("dependency"),
                samples=[
                    MetricSample(
                        timestamp=datetime.fromtimestamp(timestamp, UTC), value=finite(value)
                    )
                    for timestamp, value in row.get("values", [])[:241]
                ],
            )
            for row in data.get("data", {}).get("result", [])[:16]
            if row.get("metric", {}).get("dependency") in {*SERVICES, None}
        ]
        return MetricResult(metric=metric, window=window, series=series)

    async def trace(
        self, service: ServiceIdentity, trace_id: str, window: TimeWindow
    ) -> TraceResult:
        organization_scope(service.organization_id, self.settings)
        if not re.fullmatch(r"[0-9a-f]{32}", trace_id):
            raise NotFoundError("Trace was not found.")
        trace = await self._json(
            self.settings.TELEMETRY_TEMPO_URL,
            f"/api/traces/{trace_id}",
            {"start": int(window.start.timestamp()), "end": math.ceil(window.end.timestamp())},
            missing=True,
        )
        names = set()
        spans = []
        for batch in trace.get("batches", trace.get("resourceSpans", [])):
            resource = attributes(batch.get("resource", {}).get("attributes", []))
            name = resource.get("service.name")
            if (
                resource.get("opspilot.org_id") != str(service.organization_id)
                or resource.get("deployment.environment.name") != service.environment
                or not isinstance(name, str)
                or name not in SERVICES
            ):
                raise NotFoundError("Trace was not found.")
            names.add(name)
            for scope in batch.get("scopeSpans", batch.get("instrumentationLibrarySpans", [])):
                for span in scope.get("spans", []):
                    identifier = bounded_id(span.get("spanId"), 8)
                    if identifier is None or bounded_id(span.get("traceId"), 16) != trace_id:
                        continue
                    operation = span.get("name", "")
                    values = {
                        key: value
                        for key, value in attributes(span.get("attributes", [])).items()
                        if key in SPAN_ATTRIBUTES
                        and (
                            isinstance(value, int)
                            or (isinstance(value, str) and SPAN_NAME.fullmatch(value))
                        )
                    }
                    start = int(span["startTimeUnixNano"])
                    spans.append(
                        SpanSummary(
                            span_id=identifier,
                            parent_span_id=bounded_id(span.get("parentSpanId"), 8),
                            service=name,
                            operation=operation if SPAN_NAME.fullmatch(operation) else "operation",
                            started_at=datetime.fromtimestamp(start / 1e9, UTC),
                            duration_ms=max(0, int(span["endTimeUnixNano"]) - start) / 1e6,
                            status=str(span.get("status", {}).get("code", "UNSET")),
                            attributes=values,
                        )
                    )
        if service.name not in names or not spans:
            raise NotFoundError("Trace was not found.")
        return TraceResult(
            trace_id=trace_id,
            spans=sorted(spans, key=lambda span: span.started_at)[:500],
            truncated=len(spans) > 500,
        )

    async def search_trace_ids(
        self, service: ServiceIdentity, window: TimeWindow, *, limit: int = 5
    ) -> list[str]:
        """Discover tenant-scoped trace IDs with a code-owned TraceQL selector."""
        organization_scope(service.organization_id, self.settings)
        limit = max(1, min(limit, 20))
        query = (
            '{ resource."opspilot.org_id" = "'
            f'{service.organization_id}" && resource.service.name = "{service.name}"'
            ' && resource."deployment.environment.name" = "development" }'
        )
        response = await self._json(
            self.settings.TELEMETRY_TEMPO_URL,
            "/api/search",
            {
                "q": query,
                "start": int(window.start.timestamp()),
                "end": int(window.end.timestamp()),
                "limit": limit,
            },
        )
        candidates = response.get("traces", [])
        if not isinstance(candidates, list):
            raise ExternalServiceError("Tempo returned an unexpected search response.")
        return [
            trace_id
            for row in candidates[:limit]
            if isinstance(row, dict)
            and (trace_id := bounded_id(row.get("traceID"), 16)) is not None
        ]

    async def errors(self, service: ServiceIdentity, window: TimeWindow) -> ErrorSummary:
        logs = await self.logs(service, window, limit=MAX_LOGS, mode="errors")
        return ErrorSummary(
            by_type=dict(Counter(log.error_type or "unknown" for log in logs)),
            scanned_errors=len(logs),
            sample_limit_reached=len(logs) == MAX_LOGS,
        )

    async def health(self, service: ServiceIdentity) -> ServiceHealth:
        window = TimeWindow.recent(5)
        latest = {}
        for metric in (MetricName.THROUGHPUT, MetricName.ERROR_RATE):
            series = (await self.metrics(service, metric, window)).series
            latest[metric] = series[0].samples[-1].value if series and series[0].samples else None
        throughput, rate = latest[MetricName.THROUGHPUT], latest[MetricName.ERROR_RATE]
        state = (
            "unknown"
            if not throughput or rate is None
            else ("unavailable" if rate >= 0.99 else "degraded" if rate >= 0.05 else "healthy")
        )
        return ServiceHealth.model_validate(
            {"state": state, "error_rate": rate, "throughput": throughput, "window": window}
        )


@asynccontextmanager
async def telemetry_store(settings: Settings | None = None) -> AsyncIterator[TelemetryStore]:
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(5, connect=1),
        trust_env=False,
        limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
    ) as client:
        yield TelemetryStore(client, settings or get_settings())
