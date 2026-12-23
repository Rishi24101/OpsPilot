"""Causal statistics and deterministic alert decisions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from math import sqrt

from app.schemas.anomaly import SIGNALS, DetectionConfig, FeatureWindow, Minutes, Severity, Signal

FLOOR: dict[Signal, float] = {
    "request_rate": 0.05,
    "error_rate": 0.015,
    "mean_latency": 0.01,
    "p95_latency": 0.015,
    "p99_latency": 0.02,
    "cpu": 0.08,
    "memory_mib": 5,
    "database_utilization": 0.08,
    "timeout_rate": 0.01,
    "order_failure_rate": 0.01,
    "payment_failure_rate": 0.01,
}


@dataclass(frozen=True)
class Baseline:
    mean: float
    std: float
    lower_quartile: float
    upper_quartile: float


@dataclass(frozen=True)
class Decision:
    state: str
    severity: Severity
    rules: tuple[str, ...] = ()
    statistics: tuple[str, ...] = ()
    score: float | None = None
    ml_flag: bool = False

    @property
    def method(self) -> str:
        if self.score is not None and self.ml_flag:
            return "combined"
        if self.rules and self.statistics:
            return "rules_and_statistics"
        return "rules" if self.rules else "statistics"


def usable(window: FeatureWindow) -> bool:
    return window.coverage >= 0.5 and all(
        window.values.get(signal) is not None for signal in SIGNALS
    )


def baselines(
    history: list[FeatureWindow], current: FeatureWindow, minutes: Minutes, minimum: int
) -> dict[Signal, Baseline]:
    boundary = current.end - timedelta(minutes=12 * minutes)
    prior = [row.values for row in history if boundary <= row.end < current.end and usable(row)]
    if len(prior) < minimum:
        return {}
    import pandas as pd

    frame = pd.DataFrame(prior, columns=list(SIGNALS), dtype=float)
    result: dict[Signal, Baseline] = {}
    for key in SIGNALS:
        samples = frame[key].dropna()
        if len(samples) >= minimum:
            result[key] = Baseline(
                float(samples.mean()),
                float(samples.std(ddof=0)),
                float(samples.quantile(0.25)),
                float(samples.quantile(0.75)),
            )
    return result


def assess(
    row: FeatureWindow,
    prior: dict[Signal, Baseline],
    config: DetectionConfig,
    score: float | None = None,
    threshold: float | None = None,
) -> Decision:
    if not usable(row):
        return Decision("unknown", "low")
    values = {key: value for key, value in row.values.items() if value is not None}
    rules = tuple(
        key for key, limit in config.thresholds.items() if key in values and values[key] >= limit
    )
    statistics: list[str] = []
    for key, baseline in prior.items():
        if key not in values:
            continue
        change = values[key] - baseline.mean
        delta = abs(change) if key == "request_rate" else change
        floor = FLOOR[key]
        if delta < floor:
            continue
        scale = max(baseline.std, floor / sqrt(2))
        spread = max(baseline.upper_quartile - baseline.lower_quartile, floor)
        iqr = values[key] > baseline.upper_quartile + config.iqr_multiplier * spread or (
            key == "request_rate"
            and values[key] < baseline.lower_quartile - config.iqr_multiplier * spread
        )
        z = delta / scale >= config.z_threshold
        relative = delta >= max(floor, abs(baseline.mean) * config.baseline_deviation)
        # Two independent checks limit alerts on noisy counters and sparse traffic.
        if sum((iqr, z, relative)) >= 2:
            statistics.append(key)
    ml = score is not None and threshold is not None and score >= threshold
    if rules or (statistics and ml) or len(statistics) >= 2:
        severe = values.get("error_rate", 0) >= 0.5 or len(rules) >= 3
        severity: Severity = (
            "critical"
            if severe and config.criticality == "critical"
            else (
                "high"
                if severe or (config.criticality == "critical" and bool(rules))
                else "medium" if rules else "low"
            )
        )
        return Decision("anomaly", severity, rules, tuple(statistics), score, ml)
    if (
        statistics
        or ml
        or any(
            key in values and values[key] >= limit * config.hysteresis
            for key, limit in config.thresholds.items()
        )
    ):
        return Decision("watch", "low", rules, tuple(statistics), score, ml)
    return Decision("clear", "low", score=score)
