"""Export bounded synthetic-lab feature fixtures and replay the holdout evaluation."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

from app.core.config import Settings
from app.schemas.anomaly import DetectionConfig, FeatureWindow, TrainingRequest
from app.schemas.telemetry import ServiceIdentity, ServiceName, TimeWindow
from app.services.anomaly_evaluation import METHODS, confusion, evaluate_model
from app.services.anomaly_features import load_features
from app.services.telemetry import TelemetryStore

SERVICES: tuple[ServiceName, ...] = ("user", "product", "order", "payment")


def read_manifest(path: Path) -> TrainingRequest:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return TrainingRequest.model_validate(
        {key: value for key, value in payload.items() if key != "seed"}
    )


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8"
    )


async def capture(request: TrainingRequest, output: Path, grafana: str) -> None:
    target = urlsplit(grafana)
    if (
        target.scheme != "http"
        or target.hostname != "127.0.0.1"
        or (
            target.username
            or target.password
            or target.path not in {"", "/"}
            or target.query
            or target.fragment
        )
    ):
        raise ValueError("Use the local Grafana HTTP origin on 127.0.0.1.")
    if request.end > datetime.now(UTC):
        raise ValueError("Wait for the collection window to close before exporting.")
    org = UUID(os.environ["TELEMETRY_ORGANIZATION_ID"])
    # The snapshot client does not connect to PostgreSQL or issue JWTs.
    settings = Settings.model_construct(
        TELEMETRY_ORGANIZATION_ID=org,
        TELEMETRY_PROMETHEUS_URL=grafana.rstrip("/") + "/api/datasources/proxy/uid/opspilot-prom",
    )
    output_data = {}
    async with httpx.AsyncClient(
        auth=("admin", os.environ["OBS_GRAFANA_PASSWORD"]),
        trust_env=False,
        timeout=5,
    ) as client:
        store = TelemetryStore(client, settings)
        for service in SERVICES:
            identity = ServiceIdentity(
                id=uuid4(), organization_id=org, name=service, environment="development"
            )
            output_data[service] = [
                row.model_dump(mode="json")
                for row in await load_features(
                    store,
                    identity,
                    TimeWindow(start=request.start, end=request.end),
                    1,
                )
            ]
    write_json(output, output_data)


def replay(request: TrainingRequest, samples: Path, output: Path) -> None:
    dataset = json.loads(samples.read_text(encoding="utf-8"))
    config = DetectionConfig(persistence=1)
    reports: dict[str, Any] = {}
    aggregate: dict[str, Any] = {}
    for service in SERVICES:
        rows = [FeatureWindow.model_validate(item) for item in dataset[service]]
        _, _, reports[service] = evaluate_model(rows, request, service, 1, config)
    for method in METHODS:
        scored = [item["methods"][method] for item in reports.values()]
        pairs = [
            (expected, observed)
            for label, expected, observed in (
                ("tp", True, True),
                ("fp", False, True),
                ("fn", True, False),
                ("tn", False, False),
            )
            for _ in range(sum(report[label] for report in scored))
        ]
        aggregate[method] = {
            **confusion(pairs),
            "unknown": sum(report["unknown"] for report in scored),
        }
    write_json(output, {"services": reports, "aggregate": aggregate})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "replay"))
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--samples", type=Path)
    parser.add_argument("--grafana", default="http://127.0.0.1:3000")
    args = parser.parse_args()
    manifest = read_manifest(args.manifest)
    if args.action == "capture":
        asyncio.run(capture(manifest, args.output, args.grafana))
    elif args.samples is None:
        parser.error("Replay requires --samples.")
    else:
        replay(manifest, args.samples, args.output)
