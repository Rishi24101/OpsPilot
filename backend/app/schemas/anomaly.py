"""Public contracts and bounded data exchanged with the detector."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

Minutes = Literal[1, 5, 15]
Severity = Literal["low", "medium", "high", "critical"]
Signal = Literal[
    "request_rate",
    "error_rate",
    "mean_latency",
    "p95_latency",
    "p99_latency",
    "cpu",
    "memory_mib",
    "database_utilization",
    "timeout_rate",
    "order_failure_rate",
    "payment_failure_rate",
]
SIGNALS: tuple[Signal, ...] = (
    "request_rate",
    "error_rate",
    "mean_latency",
    "p95_latency",
    "p99_latency",
    "cpu",
    "memory_mib",
    "database_utilization",
    "timeout_rate",
    "order_failure_rate",
    "payment_failure_rate",
)


class DetectionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    criticality: Literal["standard", "critical"] = "standard"
    thresholds: dict[Signal, Annotated[FiniteFloat, Field(gt=0)]] = Field(
        default_factory=lambda: {
            "error_rate": 0.05,
            "p95_latency": 0.35,
            "p99_latency": 0.8,
            "cpu": 0.75,
            "memory_mib": 128,
            "database_utilization": 0.75,
            "timeout_rate": 0.02,
            "order_failure_rate": 0.03,
            "payment_failure_rate": 0.03,
        }
    )
    z_threshold: float = Field(3.0, ge=2, le=8)
    iqr_multiplier: float = Field(1.5, ge=1, le=5)
    baseline_deviation: float = Field(0.5, ge=0.2, le=5)
    minimum_baseline: int = Field(4, ge=3, le=12)
    persistence: int = Field(2, ge=1, le=6)
    recovery_windows: int = Field(2, ge=1, le=6)
    hysteresis: float = Field(0.8, ge=0.3, le=0.99)
    cooldown_windows: int = Field(2, ge=0, le=12)
    ml_threshold: float | None = Field(None, ge=0.45, le=0.95)


class FeatureWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    end: datetime
    coverage: float = Field(ge=0, le=1)
    values: dict[Signal, FiniteFloat | None]

    @model_validator(mode="after")
    def check_grid(self) -> Self:
        if self.end.utcoffset() is None or self.end.second or self.end.microsecond:
            raise ValueError("A window needs a timezone-aware minute boundary.")
        for name, value in self.values.items():
            if value is not None and (
                value < 0 or (name in {"error_rate", "database_utilization"} and value > 1)
            ):
                raise ValueError("Feature value is outside its valid range.")
        return self


class ScenarioLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    service: Literal["user", "product", "order", "payment"]
    category: str = Field(pattern=r"^[a-z_]{2,40}$")
    start: datetime
    end: datetime
    expected_symptoms: str = Field(max_length=160)

    @model_validator(mode="after")
    def check_window(self) -> Self:
        if self.start.utcoffset() is None or self.end.utcoffset() is None or self.start >= self.end:
            raise ValueError("Scenario timestamps must be ordered and timezone-aware.")
        return self


class TrainingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: datetime
    training_end: datetime
    validation_end: datetime
    end: datetime
    scenarios: list[ScenarioLabel] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def chronological(self) -> Self:
        dates = (self.start, self.training_end, self.validation_end, self.end)
        if any(value.utcoffset() is None for value in dates) or not (
            self.start < self.training_end < self.validation_end < self.end
        ):
            raise ValueError("Provide ordered, timezone-aware split boundaries.")
        if (self.end - self.start).total_seconds() > 86400:
            raise ValueError("A training request can read at most 24 hours of telemetry.")
        if any(label.start < self.start or label.end > self.end for label in self.scenarios):
            raise ValueError("Scenario labels must lie inside the dataset.")
        return self


class AnomalyView(BaseModel):
    model_config = ConfigDict(
        from_attributes=True, protected_namespaces=("model_validate", "model_dump")
    )

    id: UUID
    organization_id: UUID
    service_id: UUID
    minutes: Minutes
    fingerprint: UUID
    detected_at: datetime
    window_start: datetime
    window_end: datetime
    last_seen_at: datetime
    recovered_at: datetime | None
    severity: Severity
    transition: str
    method: str
    occurrences: int
    snapshot: dict[str, Any]
    violations: list[str]
    evidence: dict[str, Any]
    score: float | None
    model_version: UUID | None


class ModelView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    organization_id: UUID
    service_id: UUID
    minutes: Minutes
    status: Literal["queued", "running", "succeeded", "failed"]
    algorithm: Literal["isolation_forest"] = "isolation_forest"
    schema_version: Literal[1] = 1
    threshold: float | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
