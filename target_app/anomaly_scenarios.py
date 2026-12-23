"""Collect a chronological, labelled experiment in the local sample shop."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx

from target_app.faults import SYMPTOMS, FaultKind
from target_app.traffic import Traffic, configure_targets

SCENARIOS = (
    ("traffic_burst", "order", None, None),
    ("elevated_latency", "product", FaultKind.LATENCY, 400),
    ("http_error_spike", "order", FaultKind.HTTP_500, None),
    ("database_failure", "user", FaultKind.DATABASE_TIMEOUT, None),
    ("payment_failure", "payment", FaultKind.PAYMENT_DECLINE, None),
    ("resource_pressure", "product", FaultKind.CPU_PRESSURE, 5),
    ("dependency_timeout", "order", FaultKind.DEPENDENCY_TIMEOUT, None),
    ("deployment_regression", "order", FaultKind.DEPLOYMENT_REGRESSION, None),
)


async def collect(output: Path, targets: dict[str, str], seed: int) -> None:
    token = os.environ["TARGET_FAULT_TOKEN"]
    headers = {"Authorization": f"Bearer {token}"}
    start = (datetime.now(UTC) + timedelta(seconds=75)).replace(second=0, microsecond=0)
    training_end = start + timedelta(minutes=8)
    validation_end = training_end + timedelta(minutes=3)
    end = validation_end + timedelta(minutes=len(SCENARIOS) + 1)
    manifest: dict[str, object] = {
        "start": start.isoformat(),
        "training_end": training_end.isoformat(),
        "validation_end": validation_end.isoformat(),
        "end": end.isoformat(),
        "seed": seed,
    }
    events: list[dict[str, str]] = []
    manifest["scenarios"] = events
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    options = argparse.Namespace(
        rate=14,
        duration=(end - datetime.now(UTC)).total_seconds() + 15,
        concurrency=12,
        seed=seed,
        burst_multiplier=1,
        targets=targets,
        scenario=None,
    )
    async with (
        httpx.AsyncClient(trust_env=False, timeout=4) as control,
        asyncio.TaskGroup() as tasks,
    ):
        traffic = tasks.create_task(Traffic(options).run())
        for index, (category, service, kind, intensity) in enumerate(SCENARIOS, 1):
            scheduled = validation_end + timedelta(minutes=index, seconds=5)
            await asyncio.sleep(max(0, (scheduled - datetime.now(UTC)).total_seconds()))
            url = targets[service] + "/_control/scenarios"
            key = str(uuid4())
            started_at = datetime.now(UTC).isoformat()
            if kind is None:
                options.rate = 40
            else:
                response = await control.post(
                    url,
                    headers=headers,
                    json={"kind": kind.value, "duration_seconds": 48, "intensity": intensity},
                )
                scenario = response.raise_for_status().json()
                key, started_at = scenario["id"], scenario["started_at"]
            try:
                await asyncio.sleep(45)
            finally:
                if kind is None:
                    options.rate = 14
                else:
                    (await control.delete(f"{url}/{key}", headers=headers)).raise_for_status()
            events.append(
                {
                    "id": key,
                    "service": service,
                    "category": category,
                    "start": started_at,
                    "end": datetime.now(UTC).isoformat(),
                    "expected_symptoms": SYMPTOMS[kind] if kind else "Higher request rate",
                }
            )
            output.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            print(f"Recorded {category}", flush=True)
    print(json.dumps(traffic.result(), sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--target", action="append", default=[])
    parser.add_argument("--seed", type=int, default=401)
    args = parser.parse_args()
    asyncio.run(collect(args.manifest, configure_targets(args.target, []), args.seed))
