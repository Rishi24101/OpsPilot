"""Opt-in verification against the isolated telemetry, PostgreSQL and Celery lab."""

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.getenv("ANOMALY_TEST_LIVE") != "1", reason="requires the anomaly Compose lab"
    ),
]


async def test_train_and_detect_with_prometheus() -> None:
    base = f"http://127.0.0.1:{int(os.getenv('API_PORT', '8000'))}/api/v1"
    product = f"http://127.0.0.1:{int(os.getenv('TARGET_PRODUCT_PORT', '8081'))}"
    headers = {"Authorization": f"Bearer {os.environ['OBS_TEST_CORE_TOKEN']}"}
    other = {"Authorization": f"Bearer {os.environ['OBS_TEST_OTHER_TOKEN']}"}
    manifest = json.loads(Path(os.environ["ANOMALY_TEST_MANIFEST"]).read_text(encoding="utf-8"))
    manifest.pop("seed", None)
    manifest["scenarios"] = [item for item in manifest["scenarios"] if item["service"] == "product"]
    async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
        service = (
            (await client.put(f"{base}/telemetry/services/by-name/product", headers=headers))
            .raise_for_status()
            .json()
        )
        url = f"{base}/anomalies/services/{service['id']}"
        assert (await client.get(f"{url}/events", headers=other)).status_code == 404
        assert (await client.get(f"{url}/events")).status_code == 401
        original = (
            (await client.get(f"{url}/configuration", headers=headers)).raise_for_status().json()
        )
        queued = await client.post(f"{url}/models", headers=headers, json=manifest)
        assert queued.status_code == 202
        model_id = queued.json()["id"]
        async with asyncio.timeout(60):
            while True:
                status = (
                    (await client.get(f"{url}/models/{model_id}", headers=headers))
                    .raise_for_status()
                    .json()
                )
                assert status["status"] != "failed", status.get("error")
                if status["status"] == "succeeded":
                    break
                await asyncio.sleep(1)
        report = (
            (await client.get(f"{url}/models/{model_id}/evaluation", headers=headers))
            .raise_for_status()
            .json()
        )
        assert report["model"]["training_windows"] >= 6
        assert report["methods"]["combined"]["per_scenario"]
        assert status["schema_version"] == 1 and status["threshold"] is not None
        assert (
            await client.get(f"{url}/models/{model_id}/evaluation", headers=other)
        ).status_code == 404

        initial = (await client.get(f"{url}/events", headers=headers)).raise_for_status().json()
        existing = {entry["id"] for entry in initial if entry["recovered_at"] is None}
        try:
            (
                await client.put(
                    f"{url}/configuration",
                    headers=headers,
                    json={
                        "enabled": True,
                        "persistence": 1,
                        "thresholds": {"p95_latency": 0.001},
                    },
                )
            ).raise_for_status()
            matching: list[dict[str, Any]] = []
            async with asyncio.timeout(125):
                while not matching:
                    (await client.get(f"{product}/products")).raise_for_status()
                    result = await client.get(
                        f"{url}/events", headers=headers, params={"state": "active"}
                    )
                    matching = [
                        item
                        for item in result.raise_for_status().json()
                        if "rule:p95_latency" in item["violations"]
                    ]
                    if not matching:
                        await asyncio.sleep(1)
            assert len(matching) == 1
            observed = matching[0]
            if existing:
                assert observed["id"] in existing
            assert observed["evidence"]["source"] == "prometheus"
            assert observed["snapshot"]["coverage"] >= 0.5
            assert (
                await client.get(f"{url}/events/{observed['id']}", headers=other)
            ).status_code == 404
        finally:
            (
                await client.put(f"{url}/configuration", headers=headers, json=original)
            ).raise_for_status()
