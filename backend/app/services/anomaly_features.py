"""Collect aligned feature windows using an internal Prometheus template catalogue."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from app.schemas.anomaly import SIGNALS, FeatureWindow, Minutes, Signal
from app.schemas.telemetry import ServiceIdentity, TimeWindow
from app.services.telemetry import TelemetryStore, finite, organization_scope, selector


def align(value: datetime, minutes: Minutes) -> datetime:
    step = 60 * minutes
    return datetime.fromtimestamp(int(value.timestamp()) // step * step, UTC)


def templates(labels: str, minutes: Minutes) -> dict[str, str]:
    duration = f"[{minutes}m]"

    def rate(metric: str) -> str:
        return f"sum(rate({metric}{labels}{duration}))"

    def gauge(metric: str) -> str:
        return f"sum(avg_over_time({metric}{labels}{duration}))"

    requests = rate("opspilot_http_requests_total")
    latency_count = rate("opspilot_http_request_duration_seconds_count")
    buckets = f"sum by (le) (rate(opspilot_http_request_duration_seconds_bucket{labels}{duration}))"
    errors = rate("opspilot_http_request_errors_total")
    return {
        "coverage": f"max(count_over_time(opspilot_process_cpu_utilization{labels}{duration}))",
        "request_rate": requests,
        "error_rate": f"(({errors}) or 0 * ({requests})) / ({requests})",
        "mean_latency": f"{rate('opspilot_http_request_duration_seconds_sum')} / {latency_count}",
        "p95_latency": f"histogram_quantile(0.95, {buckets})",
        "p99_latency": f"histogram_quantile(0.99, {buckets})",
        "cpu": gauge("opspilot_process_cpu_utilization"),
        "memory_mib": f"{gauge('opspilot_process_memory_bytes')} / 1048576",
        "database_utilization": f"{gauge('opspilot_db_connections_in_use')} / {gauge('opspilot_db_connections_capacity')}",
        "timeout_rate": rate("opspilot_dependency_timeouts_total"),
        "order_failure_rate": rate("opspilot_order_failures_total"),
        "payment_failure_rate": rate("opspilot_payment_failures_total"),
    }


async def load_features(
    store: TelemetryStore, service: ServiceIdentity, window: TimeWindow, minutes: Minutes
) -> list[FeatureWindow]:
    organization_scope(service.organization_id, store.settings)
    step = minutes * 60
    first = align(window.start, minutes) + timedelta(minutes=minutes)
    end = align(window.end, minutes)
    if first > end:
        return []
    limit = asyncio.Semaphore(4)

    async def load(name: str, expression: str) -> tuple[str, dict[int, float | None]]:
        async with limit:
            data = await store._prometheus_range(expression, first, end, step)
        return name, {
            int(stamp): finite(value)
            for item in data.get("data", {}).get("result", [])[:1]
            for stamp, value in item.get("values", [])
        }

    series = dict(
        await asyncio.gather(
            *(load(name, query) for name, query in templates(selector(service), minutes).items())
        )
    )
    result = []
    for stamp in range(int(first.timestamp()), int(end.timestamp()) + 1, step):
        coverage = min(1.0, max(0.0, (series["coverage"].get(stamp) or 0) / (step / 5)))
        values: dict[Signal, float | None] = {}
        for signal in SIGNALS:
            value = series[signal].get(stamp)
            values[signal] = (
                value
                if value is not None
                and value >= 0
                and (signal not in {"error_rate", "database_utilization"} or value <= 1)
                else None
            )
        result.append(
            FeatureWindow(end=datetime.fromtimestamp(stamp, UTC), coverage=coverage, values=values)
        )
    return result
