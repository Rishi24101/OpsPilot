"""Export only explicit, allowlisted operational measurements and span attributes."""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager
from time import time_ns
from typing import Any

import psutil  # type: ignore[import-untyped]
from opentelemetry._logs import SeverityNumber
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.metrics import NoOpMeterProvider, Observation
from opentelemetry.sdk._logs import LoggerProvider, LogRecord
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation, View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import NoOpTracerProvider, Span, SpanKind, StatusCode, TraceFlags
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

PROPAGATOR = TraceContextTextMapPropagator()
DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)


class Telemetry:
    def __init__(
        self,
        tracer: TracerProvider | None = None,
        meter: MeterProvider | None = None,
        logs: LoggerProvider | None = None,
    ) -> None:
        self.providers = (tracer, meter, logs)
        self.tracer = (tracer or NoOpTracerProvider()).get_tracer("opspilot.target")
        self.logger = logs.get_logger("opspilot.target") if logs else None
        instruments = (meter or NoOpMeterProvider()).get_meter("opspilot.target")
        self.requests = instruments.create_counter("opspilot_http_requests")
        self.errors = instruments.create_counter("opspilot_http_request_errors")
        self.duration = instruments.create_histogram("opspilot_http_request_duration", unit="s")
        self.dependency_duration = instruments.create_histogram(
            "opspilot_dependency_duration", unit="s"
        )
        self.order_failures = instruments.create_counter("opspilot_order_failures")
        self.payment_failures = instruments.create_counter("opspilot_payment_failures")
        self.timeouts = instruments.create_counter("opspilot_dependency_timeouts")
        for counter in (self.order_failures, self.payment_failures, self.timeouts):
            counter.add(0)
        self.active_requests = instruments.create_up_down_counter("opspilot_http_active_requests")

    @classmethod
    def from_environment(cls, service: str, pool: Any) -> Telemetry:
        endpoint = os.getenv("TARGET_OTLP_ENDPOINT", "").rstrip("/")
        if not endpoint:
            return cls()
        resource = Resource(
            {
                "service.name": service,
                "service.version": os.getenv("TARGET_VERSION", "0.2.0"),
                "deployment.environment.name": os.getenv("TARGET_ENV", "development"),
            }
        )
        headers = {"Authorization": "Bearer " + os.environ["TARGET_OTLP_TOKEN"]}
        tracer = TracerProvider(resource=resource, sampler=ALWAYS_ON, shutdown_on_exit=False)
        tracer.add_span_processor(
            BatchSpanProcessor(
                OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces", headers=headers, timeout=2),
                max_queue_size=512,
                max_export_batch_size=64,
                schedule_delay_millis=750,
            )
        )
        logs = LoggerProvider(resource=resource, shutdown_on_exit=False)
        logs.add_log_record_processor(
            BatchLogRecordProcessor(
                OTLPLogExporter(endpoint=f"{endpoint}/v1/logs", headers=headers, timeout=2),
                max_queue_size=512,
                max_export_batch_size=64,
                schedule_delay_millis=750,
            )
        )
        reader = PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics", headers=headers, timeout=2),
            export_interval_millis=5000,
            export_timeout_millis=3000,
        )
        meter = MeterProvider(
            resource=resource,
            metric_readers=[reader],
            shutdown_on_exit=False,
            views=[
                View(
                    instrument_name=name,
                    aggregation=ExplicitBucketHistogramAggregation(boundaries=DURATION_BUCKETS),
                )
                for name in ("opspilot_http_request_duration", "opspilot_dependency_duration")
            ],
        )
        instruments = meter.get_meter("opspilot.target")
        process = psutil.Process()

        def cpu(_options: object) -> Iterator[Observation]:
            yield Observation(process.cpu_percent() / 100)

        def memory(_options: object) -> Iterator[Observation]:
            yield Observation(process.memory_info().rss)

        def db_used(_options: object) -> Iterator[Observation]:
            yield Observation(pool.get_size() - pool.get_idle_size())

        def db_capacity(_options: object) -> Iterator[Observation]:
            yield Observation(pool.get_max_size())

        instruments.create_observable_gauge("opspilot_process_cpu_utilization", [cpu])
        instruments.create_observable_gauge("opspilot_process_memory", [memory], unit="By")
        instruments.create_observable_gauge("opspilot_db_connections_in_use", [db_used])
        instruments.create_observable_gauge("opspilot_db_connections_capacity", [db_capacity])
        return cls(tracer, meter, logs)

    def span(
        self,
        name: str,
        kind: SpanKind,
        attributes: Mapping[str, str | int],
        *,
        parent: dict[str, str] | None = None,
    ) -> AbstractContextManager[Span]:
        return self.tracer.start_as_current_span(
            name,
            context=PROPAGATOR.extract(parent) if parent is not None else None,
            kind=kind,
            attributes=attributes,
            record_exception=False,
            set_status_on_exception=False,
        )

    def record_request(self, method: str, route: str, status: int, elapsed: float) -> None:
        labels = {"method": method, "route": route, "status_class": f"{status // 100}xx"}
        self.requests.add(1, labels)
        self.duration.record(elapsed, labels)
        if status >= 500:
            self.errors.add(1, labels)

    def emit(self, body: str, trace_id: str | None, span_id: str | None, severity: str) -> None:
        if self.logger is None:
            return
        self.logger.emit(
            LogRecord(
                timestamp=time_ns(),
                trace_id=int(trace_id, 16) if trace_id else 0,
                span_id=int(span_id, 16) if span_id else 0,
                trace_flags=TraceFlags(
                    TraceFlags.SAMPLED if trace_id and span_id else TraceFlags.DEFAULT
                ),
                severity_text=severity,
                severity_number=getattr(SeverityNumber, severity),
                body=body,
            )
        )

    def shutdown(self) -> None:
        for provider in self.providers:
            if provider is not None:
                provider.shutdown()


def result(span: Span, status: int) -> None:
    span.set_attribute("http.response.status_code", status)
    if status >= 500:
        span.set_status(StatusCode.ERROR)
