from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pydantic import ValidationError

from target_app import order, payment, product, user
from target_app.common import Trace, create_app
from target_app.faults import FaultKind, FaultRegistry, FaultRequest
from target_app.schemas import ItemList
from target_app.traffic import configure_targets


def test_openapi_documents_business_operations() -> None:
    for app, route in (
        (user.app, "/customers"),
        (product.app, "/products"),
        (order.app, "/orders"),
        (payment.app, "/payments/{order_id}"),
    ):
        assert {route, "/health/live", "/health/ready"} <= set(app.openapi()["paths"])


def test_payload_and_traffic_sandbox_validation() -> None:
    lines = ItemList.model_validate(
        {"items": [{"sku": "b", "quantity": 1}, {"sku": "a", "quantity": 2}]}
    )
    assert [line.sku for line in lines.items] == ["a", "b"]
    with pytest.raises(ValidationError):
        ItemList.model_validate({"items": [{"sku": "a", "quantity": 1}] * 2})
    with pytest.raises(ValueError, match="Public destinations"):
        configure_targets(["order=http://8.8.8.8"], ["http://8.8.8.8"])
    with pytest.raises(ValueError, match="Public destinations"):
        configure_targets(["order=http://169.254.169.254"], ["http://169.254.169.254"])
    with pytest.raises(ValueError, match="exact --allow-target"):
        configure_targets(["order=http://order:8080"], [])
    assert (
        configure_targets(["order=http://order:8080"], ["http://order:8080"])["order"]
        == "http://order:8080"
    )
    assert configure_targets(["order=http://[::1]:18082"], [])["order"] == "http://[::1]:18082"


@pytest.mark.parametrize(
    ("kind", "intensity"),
    [(FaultKind.LATENCY, 501), (FaultKind.CPU_PRESSURE, 6), (FaultKind.MEMORY_PRESSURE, 5)],
)
def test_fault_limits(kind: FaultKind, intensity: int) -> None:
    with pytest.raises(ValidationError):
        FaultRequest(kind=kind, duration_seconds=1, intensity=intensity)


@pytest.mark.asyncio
async def test_fault_auth_expiry_and_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TARGET_FAULTS_ENABLED", raising=False)
    monkeypatch.setenv("TARGET_ENV", "development")
    token = uuid4().hex
    monkeypatch.setenv("TARGET_FAULT_TOKEN", token)
    app = create_app("payment")

    @app.get("/example")
    async def example() -> dict[str, bool]:
        return {"ok": True}

    clock = datetime.now(UTC)
    app.state.faults.clock = lambda _timezone: clock
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        endpoint = "/_control/scenarios"
        payload = {"kind": "unavailable", "duration_seconds": 1}
        headers = {"Authorization": f"Bearer {token}"}
        assert (await client.post(endpoint, json=payload, headers=headers)).status_code == 404
        monkeypatch.setenv("TARGET_FAULTS_ENABLED", "true")
        monkeypatch.setenv("TARGET_ENV", "production")
        assert (await client.post(endpoint, json=payload, headers=headers)).status_code == 404
        monkeypatch.setenv("TARGET_ENV", "development")
        assert (await client.post(endpoint, json=payload)).status_code == 401
        assert (await client.get(endpoint, headers=headers)).json() is None
        started = await client.post(endpoint, json=payload, headers=headers)
        assert started.status_code == 201
        first = started.json()
        assert first["target_service"] == "payment" and first["expected_symptoms"]
        assert (await client.post(endpoint, json=payload, headers=headers)).status_code == 409
        assert (await client.get("/health/live")).status_code == 200
        readiness = await client.get("/health/ready")
        assert readiness.status_code == 503 and readiness.json()["state"] == "unavailable"
        assert (await client.get("/example")).status_code == 503
        clock += timedelta(seconds=2)
        assert (await client.get("/example")).status_code == 200
        assert (await client.get(endpoint, headers=headers)).json() is None
        restarted = await client.post(endpoint, json=payload, headers=headers)
        assert (
            await client.delete(f"{endpoint}/{first['id']}", headers=headers)
        ).status_code == 409
        assert (
            await client.delete(f"{endpoint}/{restarted.json()['id']}", headers=headers)
        ).status_code == 204
        assert (await client.get("/example")).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "intensity", "error"),
    [
        (FaultKind.HTTP_500, None, 500),
        (FaultKind.DATABASE_TIMEOUT, None, 503),
        (FaultKind.DEPLOYMENT_REGRESSION, None, 422),
        (FaultKind.CPU_PRESSURE, 1, None),
        (FaultKind.MEMORY_PRESSURE, 1, None),
        (FaultKind.LATENCY, 20, None),
    ],
)
async def test_bounded_business_fault(
    kind: FaultKind, intensity: int | None, error: int | None
) -> None:
    registry = FaultRegistry("order")
    registry.start(FaultRequest(kind=kind, duration_seconds=1, intensity=intensity))
    if error:
        with pytest.raises(HTTPException) as exc:
            await registry.apply("POST")
        assert exc.value.status_code == error
    else:
        await registry.apply("POST")


@pytest.mark.asyncio
async def test_trace_and_log_are_correlated_without_request_data(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app("demo")

    @app.get("/profile/{secret}")
    async def view(secret: str) -> dict[str, bool]:
        return {"ok": bool(secret)}

    trace_id, parent = "4" * 32, "7" * 16
    traceparent = f"00-{trace_id}-{parent}-01"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/profile/private-value?email=private@example.test",
            headers={"X-Request-ID": "demo-123", "traceparent": traceparent},
        )
    assert response.headers["x-request-id"] == "demo-123"
    assert response.headers["traceparent"].split("-")[1] == trace_id
    assert response.headers["traceparent"].split("-")[2] != parent
    raw = capsys.readouterr().out
    assert "private" not in raw
    event = json.loads(raw)
    assert event["route"] == "/profile/{secret}"
    assert event["trace_id"] == trace_id and event["request_id"] == "demo-123"
    assert event["status_code"] == 200 and event["duration_ms"] >= 0
    fresh = Trace.incoming("?", f"00-{'0' * 32}-{parent}-00", "ignored=1")
    assert int(fresh.trace_id, 16) and fresh.tracestate is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payment_status", "new_state", "error"),
    [("SUCCEEDED", "FINALIZING", None), ("CANCELLED", "RELEASING", "payment_timeout")],
)
async def test_payment_reconciliation_after_deadline(
    monkeypatch: pytest.MonkeyPatch, payment_status: str, new_state: str, error: str | None
) -> None:
    order_id = uuid4()
    call = AsyncMock(
        return_value={
            "order_id": order_id,
            "amount_cents": 150,
            "status": payment_status,
            "created_at": datetime.now(UTC),
        }
    )
    change = AsyncMock()
    monkeypatch.setattr(order, "call", call)
    monkeypatch.setattr(order, "transition", change)
    db = AsyncMock()
    await order.advance(
        FastAPI(),
        db,
        {
            "id": order_id,
            "state": "PAYING",
            "total_cents": 150,
            "deadline_at": datetime.now(UTC) - timedelta(seconds=1),
        },
    )
    assert call.call_args.args[1:] == (
        "payment",
        "PUT",
        f"/payments/{order_id}/cancel",
        {"amount_cents": 150},
    )
    change.assert_awaited_once_with(db, order_id, new_state, **({"error": error} if error else {}))
