"""Live tests against the isolated Docker Compose target stack."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from target_app.faults import FaultKind

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        os.getenv("TARGET_TEST_LIVE") != "1", reason="requires isolated Compose stack"
    ),
]
ROOT = Path(__file__).resolve().parents[2]


class Shop:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self.control = {"Authorization": "Bearer " + os.environ["TARGET_FAULT_TOKEN"]}
        self.internal = {"X-Target-Internal-Token": os.environ["TARGET_INTERNAL_TOKEN"]}

    async def request(self, method: str, service: str, path: str, **kwargs: Any) -> httpx.Response:
        ports = {"user": 8080, "product": 8081, "order": 8082, "payment": 8083}
        port = int(os.getenv(f"TARGET_{service.upper()}_PORT", str(ports[service])))
        return await self.client.request(method, f"http://127.0.0.1:{port}{path}", **kwargs)

    async def customer(self) -> str:
        response = await self.request(
            "POST",
            "user",
            "/customers",
            json={"email": f"shopper-{uuid4().hex}@example.test", "display_name": "Shopper"},
        )
        return str(response.raise_for_status().json()["id"])

    async def product(self, price: int, stock: int) -> str:
        sku = f"item-{uuid4().hex}"
        response = await self.request(
            "POST",
            "product",
            "/products",
            json={
                "sku": sku,
                "name": "Synthetic product",
                "price_cents": price,
                "available": stock,
            },
        )
        response.raise_for_status()
        return sku

    async def stock(self, sku: str) -> tuple[int, int]:
        row = (await self.request("GET", "product", f"/products/{sku}")).raise_for_status().json()
        return row["available"], row["reserved"]

    async def checkout(
        self, order_id: str, payload: dict[str, Any], trace_headers: dict[str, str] | None = None
    ) -> httpx.Response:
        return await self.request(
            "POST",
            "order",
            "/orders",
            json=payload,
            headers={**(trace_headers or {}), "Idempotency-Key": order_id},
        )

    async def complete(self, order_id: str, *, timeout: float = 35) -> dict[str, Any]:
        async with asyncio.timeout(timeout):
            while True:
                response = await self.request("GET", "order", f"/orders/{order_id}")
                data: dict[str, Any] = response.raise_for_status().json()
                if data["state"] in {"CONFIRMED", "REJECTED"}:
                    return data
                await asyncio.sleep(0.15)

    @asynccontextmanager
    async def fault(
        self, service: str, kind: FaultKind, seconds: int, **settings: Any
    ) -> AsyncIterator[None]:
        started = await self.request(
            "POST",
            service,
            "/_control/scenarios",
            headers=self.control,
            json={"kind": kind, "duration_seconds": seconds, **settings},
        )
        scenario = started.raise_for_status().json()["id"]
        try:
            yield
        finally:
            response = await self.request(
                "DELETE", service, f"/_control/scenarios/{scenario}", headers=self.control
            )
            assert response.status_code == 204


@pytest_asyncio.fixture
async def shop() -> AsyncIterator[Shop]:
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        yield Shop(client)


def compose(*args: str) -> str:
    project = os.environ["TARGET_TEST_COMPOSE_PROJECT"]
    if not project.startswith("opspilot-phase02-"):
        raise ValueError("Use a disposable Phase 02 Compose project.")
    command = [
        "docker",
        "compose",
        "--env-file",
        os.environ["TARGET_TEST_ENV_FILE"],
        "-f",
        "docker-compose.phase02.yml",
        "-p",
        project,
        *args,
    ]
    return subprocess.run(
        command, cwd=ROOT, check=True, capture_output=True, text=True, timeout=45
    ).stdout


async def test_healthy_deployment_and_versioned_postgresql(shop: Shop) -> None:
    services = {
        "user": "customers",
        "product": "catalogue",
        "order": "orders",
        "payment": "payments",
    }
    for service, database in services.items():
        assert (await shop.request("GET", service, "/health/live")).json()["state"] == "healthy"
        assert (await shop.request("GET", service, "/health/ready")).json()["state"] == "healthy"
        assert (await shop.request("GET", service, "/openapi.json")).status_code == 200
        version = await asyncio.to_thread(
            compose,
            "exec",
            "-T",
            f"{service}-db",
            "psql",
            "-U",
            "shop",
            "-d",
            database,
            "-tAc",
            "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1",
        )
        assert version.strip().endswith(".sql")


async def test_customer_product_multi_item_and_duplicate_checkout(shop: Shop) -> None:
    email = f"customer-{uuid4().hex}@example.test"
    created = await shop.request(
        "POST", "user", "/customers", json={"email": email.upper(), "display_name": "First Name"}
    )
    assert created.status_code == 201 and created.json()["email"] == email
    customer_id = created.json()["id"]
    duplicate = await shop.request(
        "POST", "user", "/customers", json={"email": email, "display_name": "Duplicate"}
    )
    assert duplicate.status_code == 409
    updated = await shop.request(
        "PATCH", "user", f"/customers/{customer_id}", json={"display_name": "Updated"}
    )
    assert updated.json()["display_name"] == "Updated"
    assert (await shop.request("GET", "user", f"/customers/{customer_id}")).json()[
        "display_name"
    ] == "Updated"
    assert (await shop.request("GET", "user", f"/customers/{customer_id}/exists")).json()[
        "exists"
    ] is True

    first, second = await asyncio.gather(shop.product(100, 5), shop.product(200, 4))
    assert (
        await shop.request(
            "PUT",
            "product",
            f"/products/{first}",
            json={
                "name": "Updated price",
                "price_cents": 125,
            },
        )
    ).status_code == 200
    assert (
        await shop.request("POST", "product", f"/products/{second}/inventory", json={"quantity": 1})
    ).status_code == 200
    items = [{"sku": first, "quantity": 2}, {"sku": second, "quantity": 3}]
    payload = {"customer_id": customer_id, "items": items}
    order_id = str(uuid4())
    trace_id = uuid4().hex
    trace_headers = {"x-request-id": order_id, "traceparent": f"00-{trace_id}-{'a' * 16}-01"}
    replies = await asyncio.gather(
        shop.checkout(order_id, payload, trace_headers),
        shop.checkout(order_id, {**payload, "items": items[::-1]}, trace_headers),
    )
    assert all(reply.status_code in {200, 202} for reply in replies)
    assert (await shop.checkout(order_id, {**payload, "items": items[:1]})).status_code == 409
    confirmed = await shop.complete(order_id)
    assert confirmed["state"] == "CONFIRMED" and confirmed["total_cents"] == 850
    logs = await asyncio.to_thread(
        compose, "logs", "--no-log-prefix", "order", "user", "product", "payment"
    )
    correlated = [
        event
        for line in logs.splitlines()
        if line.startswith("{")
        if (event := json.loads(line)).get("request_id") == order_id
    ]
    assert {event["service"] for event in correlated} == {"order", "user", "product", "payment"}
    assert all(event["trace_id"] == trace_id for event in correlated)
    assert await shop.stock(first) == (3, 0)
    assert await shop.stock(second) == (2, 0)
    assert (await shop.checkout(order_id, payload)).status_code == 200
    payment_path = f"/payments/{order_id}"
    assert (await shop.request("GET", "payment", payment_path)).status_code == 401
    paid = await shop.request("GET", "payment", payment_path, headers=shop.internal)
    retried = await shop.request(
        "PUT",
        "payment",
        payment_path,
        headers=shop.internal,
        json={"amount_cents": 850, "payment_method": "demo-approved"},
    )
    assert paid.json() == retried.json()
    conflict = await shop.request(
        "PUT",
        "payment",
        payment_path,
        headers=shop.internal,
        json={"amount_cents": 800, "payment_method": "demo-approved"},
    )
    assert conflict.status_code == 409


async def test_decline_and_concurrent_checkout_do_not_oversell(shop: Shop) -> None:
    customer, sku = await asyncio.gather(shop.customer(), shop.product(75, 1))
    item = {"items": [{"sku": sku, "quantity": 1}]}
    decline_id = str(uuid4())
    async with shop.fault("payment", FaultKind.PAYMENT_DECLINE, 8):
        assert (
            await shop.checkout(decline_id, {"customer_id": customer, **item})
        ).status_code == 202
        declined = await shop.complete(decline_id)
        assert declined["state"] == "REJECTED" and declined["error_code"] == "payment_declined"
        assert await shop.stock(sku) == (1, 0)
    ids = [str(uuid4()), str(uuid4())]
    await asyncio.gather(*(shop.checkout(key, {"customer_id": customer, **item}) for key in ids))
    results = await asyncio.gather(*(shop.complete(key) for key in ids))
    assert {row["state"] for row in results} == {"CONFIRMED", "REJECTED"}
    loser = next(row for row in results if row["state"] == "REJECTED")
    assert loser["error_code"] == "insufficient_inventory"
    assert await shop.stock(sku) == (0, 0)
    assert (
        await shop.request("GET", "payment", f"/payments/{loser['id']}", headers=shop.internal)
    ).status_code == 404
    unknown = str(uuid4())
    await shop.checkout(unknown, {"customer_id": str(uuid4()), **item})
    assert (await shop.complete(unknown))["error_code"] == "customer_not_found"


async def test_payment_timeout_recovers_after_order_restart(shop: Shop) -> None:
    customer, sku = await asyncio.gather(shop.customer(), shop.product(95, 3))
    key = str(uuid4())
    async with shop.fault(
        "payment", FaultKind.LATENCY, 10, intensity=500, latency_position="after"
    ):
        await shop.checkout(key, {"customer_id": customer, "items": [{"sku": sku, "quantity": 2}]})
        async with asyncio.timeout(7):
            while True:
                result = await shop.request(
                    "GET", "payment", f"/payments/{key}", headers=shop.internal
                )
                if result.status_code == 200:
                    assert result.json()["status"] == "SUCCEEDED"
                    break
                await asyncio.sleep(0.1)
        pending = await shop.request("GET", "order", f"/orders/{key}")
        assert pending.json()["state"] == "PAYING"
        assert await shop.stock(sku) == (1, 2)
        await asyncio.to_thread(compose, "restart", "order")
        async with asyncio.timeout(12):
            while True:
                try:
                    if (await shop.request("GET", "order", "/health/live")).status_code == 200:
                        break
                except httpx.RequestError:
                    pass
                await asyncio.sleep(0.2)
    assert (await shop.complete(key))["state"] == "CONFIRMED"
    assert await shop.stock(sku) == (1, 0)


async def test_abandoned_payment_cancels_and_releases_inventory(shop: Shop) -> None:
    customer, sku = await asyncio.gather(shop.customer(), shop.product(155, 3))
    key = str(uuid4())
    timeout = int(os.getenv("TARGET_ORDER_TIMEOUT_SECONDS", "12"))
    async with shop.fault("payment", FaultKind.UNAVAILABLE, timeout + 6):
        await shop.checkout(key, {"customer_id": customer, "items": [{"sku": sku, "quantity": 2}]})
        async with asyncio.timeout(6):
            while await shop.stock(sku) != (1, 2):
                await asyncio.sleep(0.1)
        assert (await shop.request("GET", "payment", "/health/ready")).status_code == 503
        assert (await shop.request("GET", "order", "/health/ready")).json()["state"] == "degraded"
        await asyncio.sleep(timeout)
    failed = await shop.complete(key)
    assert failed["state"] == "REJECTED" and failed["error_code"] == "payment_timeout"
    assert await shop.stock(sku) == (3, 0)
    delayed = await shop.request(
        "PUT",
        "payment",
        f"/payments/{key}",
        headers=shop.internal,
        json={
            "amount_cents": 310,
            "payment_method": "demo-approved",
        },
    )
    assert delayed.json()["status"] == "CANCELLED"


async def test_released_reservations_cannot_be_reopened(shop: Shop) -> None:
    sku = await shop.product(100, 2)
    path = f"/reservations/{uuid4()}"
    body = {"items": [{"sku": sku, "quantity": 1}]}
    assert (await shop.request("PUT", "product", path, json=body)).status_code == 401
    for _ in range(2):
        held = await shop.request("PUT", "product", path, json=body, headers=shop.internal)
        assert held.json()["state"] == "RESERVED"
        assert await shop.stock(sku) == (1, 1)
    for _ in range(2):
        released = await shop.request("PUT", "product", f"{path}/release", headers=shop.internal)
        assert released.json()["state"] == "RELEASED"
        assert await shop.stock(sku) == (2, 0)
    late = await shop.request("PUT", "product", path, json=body, headers=shop.internal)
    assert late.json()["state"] == "RELEASED"
    assert await shop.stock(sku) == (2, 0)
