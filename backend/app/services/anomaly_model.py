"""Fit sklearn models and export the fitted forest as inert, validated JSON."""

from __future__ import annotations

from math import log
from typing import Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator
from sklearn import __version__ as sklearn_version  # type: ignore[import-untyped]
from sklearn.ensemble import IsolationForest  # type: ignore[import-untyped]

from app.schemas.anomaly import SIGNALS, FeatureWindow, Signal
from app.services.anomaly_detection import usable

SCHEMA_VERSION = 1
MIN_TRAIN = 6


def leaf_path(size: int) -> float:
    if size < 2:
        return 0.0
    if size == 2:
        return 1.0
    return 2 * (log(size - 1) + np.euler_gamma) - 2 * (size - 1) / size


Node = tuple[int, FiniteFloat, int, int, FiniteFloat]


class Forest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    features: tuple[Signal, ...]
    sample_size: int = Field(ge=2, le=128)
    trees: list[list[Node]] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def valid_forest(self) -> Self:
        if self.features != SIGNALS:
            raise ValueError("Unsupported feature schema.")
        for tree in self.trees:
            if not 1 <= len(tree) <= 255:
                raise ValueError("Invalid tree size.")
            for index, (feature, _threshold, left, right, correction) in enumerate(tree):
                leaf = feature == -1 and left == right == -1 and correction >= 0
                branch = 0 <= feature < len(self.features) and index < left < right < len(tree)
                if not (leaf or branch):
                    raise ValueError("Invalid tree node.")
        return self

    def score(self, window: FeatureWindow) -> float | None:
        vector = feature_vector(window)
        return self.score_vector(vector) if vector is not None else None

    def score_vector(self, values: list[float]) -> float:
        samples = np.asarray(values, dtype=np.float32)
        depth = 0.0
        for tree in self.trees:
            index = 0
            while True:
                feature, threshold, left, right, correction = tree[index]
                if feature == -1:
                    depth += correction
                    break
                depth += 1
                index = left if float(samples[feature]) <= threshold else right
        return float(2 ** (-depth / (len(self.trees) * leaf_path(self.sample_size))))


def feature_vector(window: FeatureWindow) -> list[float] | None:
    if not usable(window):
        return None
    values = [window.values.get(key) for key in SIGNALS]
    if any(value is None for value in values):
        return None
    return [value for value in values if value is not None]


def fit(windows: list[FeatureWindow], seed: int = 401) -> tuple[Forest, dict[str, str | int]]:
    data = [vector for row in windows if (vector := feature_vector(row)) is not None]
    if len(data) < MIN_TRAIN:
        raise ValueError("At least six complete normal training windows are required.")
    estimator = IsolationForest(
        n_estimators=48,
        max_samples=min(128, len(data)),
        random_state=seed,
        n_jobs=1,
        max_features=1.0,
    ).fit(np.asarray(data, dtype=np.float32))
    trees: list[list[Node]] = []
    for tree in (item.tree_ for item in estimator.estimators_):
        trees.append(
            [
                (
                    (-1, -2.0, -1, -1, leaf_path(int(count)))
                    if left < 0
                    else (int(feature), float(threshold), int(left), int(right), 0.0)
                )
                for feature, threshold, left, right, count in zip(
                    tree.feature,
                    tree.threshold,
                    tree.children_left,
                    tree.children_right,
                    tree.n_node_samples,
                    strict=True,
                )
            ]
        )
    return (
        Forest(features=SIGNALS, sample_size=int(estimator.max_samples_), trees=trees),
        {"sklearn": str(sklearn_version), "seed": seed, "training_windows": len(data)},
    )
