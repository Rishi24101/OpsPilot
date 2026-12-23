from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

ServiceName = Literal["user", "product", "order", "payment"]
TraceID = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
SpanID = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]
Version = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}$")]
SafeCode = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_. -]{1,64}$")]


class TimeWindow(BaseModel):
    start: datetime
    end: datetime

    @model_validator(mode="after")
    def bounded(self) -> Self:
        if self.start.utcoffset() is None or self.end.utcoffset() is None:
            raise ValueError("Specify a time zone for start and end.")
        if not timedelta(0) < self.end - self.start <= timedelta(hours=24):
            raise ValueError("The time window must be positive and at most 24 hours.")
        if self.end > datetime.now(UTC) + timedelta(minutes=1):
            raise ValueError("The end time is in the future.")
        return self

    @classmethod
    def recent(cls, minutes: int) -> Self:
        end = datetime.now(UTC)
        return cls(start=end - timedelta(minutes=minutes), end=end)


class ServiceIdentity(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organization_id: UUID
    name: ServiceName
    environment: Literal["development"]


class DeploymentEvent(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    organization_id: UUID
    service_id: UUID
    event_id: UUID
    version: Version
    deployed_at: datetime


class TelemetryLog(BaseModel):
    timestamp: datetime
    severity: Literal["INFO", "WARN", "ERROR"]
    service: ServiceName
    environment: Literal["development"]
    request_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,80}$")] | None
    trace_id: TraceID | None
    span_id: SpanID | None
    route: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_/<>{}.-]{1,120}$")]
    operation: SafeCode
    status_code: int
    error_type: SafeCode | None
    deployment_version: Version
    duration_ms: float
    event_id: UUID | None = None


class MetricName(StrEnum):
    REQUESTS = "requests"
    THROUGHPUT = "throughput"
    ERRORS = "errors"
    ERROR_RATE = "error_rate"
    P50 = "p50"
    P95 = "p95"
    P99 = "p99"
    CPU = "cpu"
    MEMORY = "memory"
    DATABASE_UTILIZATION = "database_utilization"
    ACTIVE_REQUESTS = "active_requests"
    ORDER_FAILURES = "order_failures"
    PAYMENT_FAILURES = "payment_failures"
    DEPENDENCY_P95 = "dependency_p95"


class MetricSample(BaseModel):
    timestamp: datetime
    value: float | None


class MetricSeries(BaseModel):
    dependency: ServiceName | None = None
    samples: list[MetricSample]


class MetricResult(BaseModel):
    metric: MetricName
    window: TimeWindow
    series: list[MetricSeries]


class SpanSummary(BaseModel):
    span_id: SpanID
    parent_span_id: SpanID | None
    service: ServiceName
    operation: str
    started_at: datetime
    duration_ms: float
    status: str
    attributes: dict[str, str | int]


class TraceResult(BaseModel):
    trace_id: TraceID
    spans: list[SpanSummary]
    truncated: bool = False


class ErrorSummary(BaseModel):
    by_type: dict[str, int]
    scanned_errors: int
    sample_limit_reached: bool


class ServiceHealth(BaseModel):
    state: Literal["healthy", "degraded", "unavailable", "unknown"]
    error_rate: float | None
    throughput: float | None
    window: TimeWindow
