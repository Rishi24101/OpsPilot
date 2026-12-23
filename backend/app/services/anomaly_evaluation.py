"""Chronological training, calibration and labelled holdout evaluation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import median
from time import perf_counter_ns
from typing import Any

import numpy as np

from app.schemas.anomaly import (
    DetectionConfig,
    FeatureWindow,
    Minutes,
    ScenarioLabel,
    TrainingRequest,
)
from app.services.anomaly_detection import assess, baselines, usable
from app.services.anomaly_model import Forest, fit

METHODS = ("rules", "statistics", "isolation_forest", "combined")


def overlaps(row: FeatureWindow, label: ScenarioLabel, minutes: Minutes) -> bool:
    return row.end > label.start and row.end - timedelta(minutes=minutes) < label.end


@dataclass(frozen=True)
class Prediction:
    end: datetime
    label: bool
    raw: dict[str, bool | None]
    alerts: dict[str, bool | None]
    latency_ms: float | None


def confusion(pairs: list[tuple[bool, bool]]) -> dict[str, int | float | None]:
    tp = sum(actual and predicted for actual, predicted in pairs)
    fp = sum(not actual and predicted for actual, predicted in pairs)
    fn = sum(actual and not predicted for actual, predicted in pairs)
    tn = sum(not actual and not predicted for actual, predicted in pairs)

    def ratio(top: int, bottom: int) -> float | None:
        return top / bottom if bottom else None

    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": ratio(tp, tp + fp),
        "recall": ratio(tp, tp + fn),
        "f1": ratio(2 * tp, 2 * tp + fp + fn),
        "false_positive_rate": ratio(fp, fp + tn),
        "false_negative_rate": ratio(fn, fn + tp),
    }


def evaluate_model(
    windows: list[FeatureWindow],
    request: TrainingRequest,
    service: str,
    minutes: Minutes,
    config: DetectionConfig,
) -> tuple[Forest, float, dict[str, Any]]:
    labels = [label for label in request.scenarios if label.service == service]
    rows = sorted(windows, key=lambda row: row.end)
    training = [
        row
        for row in rows
        if request.start < row.end <= request.training_end
        and not any(overlaps(row, label, minutes) for label in labels)
    ]
    forest, meta = fit(training)
    validation = [
        score
        for row in rows
        if request.training_end < row.end <= request.validation_end
        and not any(overlaps(row, label, minutes) for label in labels)
        and (score := forest.score(row)) is not None
    ]
    if len(validation) < 2:
        raise ValueError("At least two complete normal validation windows are required.")
    threshold = config.ml_threshold or min(0.95, max(0.55, float(np.quantile(validation, 0.95))))
    streaks = dict.fromkeys(METHODS, 0)
    predictions = []
    previous = request.validation_end
    for row in rows:
        if not request.validation_end < row.end <= request.end:
            continue
        if row.end - previous != timedelta(minutes=minutes):
            streaks = dict.fromkeys(METHODS, 0)
        previous = row.end
        start = perf_counter_ns()
        score = forest.score(row)
        latency = (perf_counter_ns() - start) / 1e6 if score is not None else None
        decision = assess(
            row, baselines(rows, row, minutes, config.minimum_baseline), config, score, threshold
        )
        raw: dict[str, bool | None] = {
            "rules": bool(decision.rules),
            "statistics": bool(decision.statistics),
            "isolation_forest": decision.ml_flag if score is not None else None,
            "combined": decision.state == "anomaly",
        }
        if not usable(row):
            raw = dict.fromkeys(METHODS)
        alerts: dict[str, bool | None] = {}
        for name, hit in raw.items():
            streaks[name] = streaks[name] + 1 if hit else 0
            alerts[name] = streaks[name] >= config.persistence if hit is not None else None
        predictions.append(
            Prediction(
                row.end,
                any(overlaps(row, label, minutes) for label in labels),
                raw,
                alerts,
                latency,
            )
        )
    if not any(prediction.latency_ms is not None for prediction in predictions):
        raise ValueError("At least one complete holdout window is required.")
    result: dict[str, Any] = {}
    for method in METHODS:
        pairs = [
            (prediction.label, alert)
            for prediction in predictions
            if (alert := prediction.alerts[method]) is not None
        ]
        per_scenario = []
        for scenario in labels:
            if scenario.end <= request.validation_end:
                continue
            relevant = [
                prediction
                for prediction in predictions
                if prediction.end > scenario.start
                and prediction.end - timedelta(minutes=minutes) < scenario.end
            ]
            hits = [item.end for item in relevant if item.alerts[method]]
            per_scenario.append(
                {
                    "category": scenario.category,
                    "observations": sum(item.alerts[method] is not None for item in relevant),
                    "alerts": len(hits),
                    "delay_seconds": (min(hits) - scenario.start).total_seconds() if hits else None,
                }
            )
        delays = [
            item["delay_seconds"]
            for item in per_scenario
            if isinstance(item["delay_seconds"], float)
        ]
        result[method] = {
            **confusion(pairs),
            "unknown": len(predictions) - len(pairs),
            "per_scenario": per_scenario,
            "median_detection_delay_seconds": median(delays) if delays else None,
        }
    elapsed = [item.latency_ms for item in predictions if item.latency_ms is not None]
    return (
        forest,
        threshold,
        {
            "model": meta,
            "threshold": threshold,
            "validation_windows": len(validation),
            "test_windows": len(predictions),
            "persistence": config.persistence,
            "p50_inference_ms": median(elapsed) if elapsed else None,
            "p95_inference_ms": float(np.quantile(elapsed, 0.95)) if elapsed else None,
            "methods": result,
        },
    )
