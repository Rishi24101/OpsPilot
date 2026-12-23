"""Durable order workflow. All side effects use the order UUID as their key."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from time import perf_counter
from typing import Annotated, Any
from uuid import UUID

import asyncpg  # type: ignore[import-untyped]
from fastapi import FastAPI, Header, HTTPException, Response
from opentelemetry.trace import SpanKind, StatusCode
from pydantic import ValidationError

from target_app.common import (
    DependencyError,
    Trace,
    create_app,
    current_signals,
    current_trace,
    dependency,
    log,
)
from target_app.faults import FaultKind
from target_app.schemas import Order, OrderCreate, Payment, Reservation

TERMINAL = {"CONFIRMED", "REJECTED"}
BATCH_SIZE = 4


async def call(
    app: FastAPI, service: str, method: str, path: str, payload: dict[str, Any] | None = None
) -> Any:
    response = await dependency(app, service, method, path, payload)
    if not response.is_success:
        raise DependencyError("dependency_rejected")
    return response.json()


async def transition(
    db: asyncpg.Connection,
    order_id: UUID,
    state: str,
    *,
    error: str | None = None,
    total: int | None = None,
    items: list[dict[str, Any]] | None = None,
) -> None:
    telemetry = current_signals.get()
    with telemetry.span("persist order state", SpanKind.CLIENT, {"db.system.name": "postgresql"}):
        await db.execute(
            """UPDATE orders SET state = $2, error_code = $3, total_cents = coalesce($4, total_cents),
               priced_items = coalesce($5, priced_items), attempts = 0,
               next_attempt_at = now(), updated_at = now() WHERE id = $1""",
            order_id,
            state,
            error,
            total,
            items,
        )
    if state == "REJECTED" and error:
        telemetry.order_failures.add(1, {"outcome": error})
        log("order", "workflow/rejected", 200, error, 0, operation="order_rejected")


async def advance(app: FastAPI, db: asyncpg.Connection, row: asyncpg.Record) -> None:
    order_id = row["id"]
    state = row["state"]
    expired = row["deadline_at"] <= datetime.now(UTC)
    stock_path = f"/reservations/{order_id}"
    payment_path = f"/payments/{order_id}"

    if state == "VALIDATING":
        if expired:
            await transition(db, order_id, "REJECTED", error="customer_validation_timeout")
            return
        found = await call(app, "user", "GET", f"/customers/{row['customer_id']}/exists")
        if found.get("exists") is True:
            await transition(db, order_id, "RESERVING")
        elif found.get("exists") is False:
            await transition(db, order_id, "REJECTED", error="customer_not_found")
        else:
            raise DependencyError("invalid_dependency_response")
    elif state == "RESERVING":
        if expired:
            await transition(db, order_id, "RELEASING", error="inventory_reservation_timeout")
            return
        result = Reservation.model_validate(
            await call(app, "product", "PUT", stock_path, {"items": row["items"]})
        )
        if result.order_id != order_id:
            raise DependencyError("invalid_dependency_response")
        if result.state == "UNAVAILABLE":
            await transition(db, order_id, "REJECTED", error="insufficient_inventory")
        elif result.state == "RESERVED":
            if [(x.sku, x.quantity) for x in result.items] != [
                (x["sku"], x["quantity"]) for x in row["items"]
            ]:
                raise DependencyError("invalid_dependency_response")
            total = sum(item.quantity * item.unit_price_cents for item in result.items)
            await transition(
                db,
                order_id,
                "PAYING",
                total=total,
                items=[item.model_dump() for item in result.items],
            )
        else:
            raise DependencyError("unexpected_reservation_state")
    elif state == "PAYING":
        body = {"amount_cents": row["total_cents"]}
        if expired:
            payment_path += "/cancel"
        else:
            body["payment_method"] = row["payment_method"]
        payment = Payment.model_validate(await call(app, "payment", "PUT", payment_path, body))
        if payment.order_id != order_id or payment.amount_cents != row["total_cents"]:
            raise DependencyError("invalid_dependency_response")
        if payment.status == "SUCCEEDED":
            await transition(db, order_id, "FINALIZING")
        else:
            outcome = "payment_declined" if payment.status == "DECLINED" else "payment_timeout"
            await transition(db, order_id, "RELEASING", error=outcome)
    elif state in {"FINALIZING", "RELEASING"}:
        committing = state == "FINALIZING"
        action = "commit" if committing else "release"
        result = Reservation.model_validate(
            await call(app, "product", "PUT", f"{stock_path}/{action}")
        )
        expected = "COMMITTED" if committing else "RELEASED"
        if result.order_id != order_id or result.state != expected:
            raise DependencyError("unexpected_reservation_state")
        await transition(
            db, order_id, "CONFIRMED" if committing else "REJECTED", error=row["error_code"]
        )


async def run_order(app: FastAPI, order_id: UUID) -> None:
    # A dedicated connection serializes one order across recovery workers. Each
    # state change commits separately and no SQL transaction spans an HTTP call.
    lock_id = int.from_bytes(order_id.bytes[:8], "big", signed=True)
    async with app.state.db.acquire(timeout=0.5) as db:
        if not await db.fetchval("SELECT pg_try_advisory_lock($1::bigint)", lock_id):
            return
        try:
            await process_order(app, db, order_id)
        finally:
            await db.execute("SELECT pg_advisory_unlock($1::bigint)", lock_id)


async def process_order(app: FastAPI, db: asyncpg.Connection, order_id: UUID) -> None:
    for _ in range(6):
        row = await db.fetchrow(
            "SELECT * FROM orders WHERE id = $1 AND next_attempt_at <= now()", order_id
        )
        if row is None or row["state"] in TERMINAL:
            return
        telemetry = app.state.telemetry
        route = f"workflow/{row['state'].lower()}"
        parent = {"traceparent": row["traceparent"]}
        if row["tracestate"]:
            parent["tracestate"] = row["tracestate"]
        with telemetry.span(route, SpanKind.INTERNAL, {}, parent=parent) as span:
            context = current_trace.set(
                Trace.incoming(row["request_id"], row["traceparent"], row["tracestate"]).with_span(
                    span
                )
            )
            signal_context = current_signals.set(telemetry)
            started = perf_counter()
            try:
                await advance(app, db, row)
                log(
                    "order",
                    route,
                    200,
                    None,
                    (perf_counter() - started) * 1000,
                    operation="workflow",
                )
            except (DependencyError, ValidationError, ValueError) as exc:
                # A capped delay with stable per-order jitter avoids lockstep retry bursts.
                delay = min(5.0, 0.2 * 2 ** min(row["attempts"], 5)) + (order_id.int % 13) / 100
                await db.execute(
                    """UPDATE orders SET attempts = least(attempts + 1, 100),
                       next_attempt_at = now() + $2::double precision * interval '1 second',
                       updated_at = now() WHERE id = $1""",
                    order_id,
                    delay,
                )
                code = (
                    exc.code if isinstance(exc, DependencyError) else "invalid_dependency_response"
                )
                span.set_status(StatusCode.ERROR)
                log(
                    "order",
                    route,
                    503,
                    code,
                    (perf_counter() - started) * 1000,
                    operation="workflow",
                )
                return
            finally:
                current_signals.reset(signal_context)
                current_trace.reset(context)


async def recover(app: FastAPI) -> None:
    current_signals.set(app.state.telemetry)
    while True:
        try:
            faults = app.state.faults
            if not (
                faults.is_active(FaultKind.DATABASE_TIMEOUT)
                or faults.is_active(FaultKind.UNAVAILABLE)
            ):
                async with app.state.db.acquire(timeout=0.5) as db:
                    due = await db.fetch(
                        """SELECT id FROM orders WHERE state NOT IN ('CONFIRMED', 'REJECTED')
                           AND next_attempt_at <= now() ORDER BY next_attempt_at, id LIMIT $1""",
                        BATCH_SIZE,
                    )
                results = await asyncio.gather(
                    *(run_order(app, row["id"]) for row in due), return_exceptions=True
                )
                for result in results:
                    if isinstance(result, Exception):
                        log("order", "workflow/recovery", 503, type(result).__name__, 0)
        except (asyncpg.PostgresError, TimeoutError, OSError) as exc:
            log("order", "workflow/recovery", 503, type(exc).__name__, 0)
        await asyncio.sleep(0.25)


async def dependencies_ready(app: FastAPI) -> bool:
    responses = await asyncio.gather(
        *(call(app, service, "GET", "/health/ready") for service in ("user", "product", "payment")),
        return_exceptions=True,
    )
    return all(
        isinstance(response, dict) and response.get("state") == "healthy" for response in responses
    )


app = create_app("order", recover=recover, check_dependencies=dependencies_ready)


@app.post("/orders", status_code=202, response_model=Order)
async def create_order(
    payload: OrderCreate,
    response: Response,
    order_id: Annotated[UUID, Header(alias="Idempotency-Key")],
) -> Order:
    items = payload.model_dump()["items"]
    trace = current_trace.get()
    deadline = max(3, min(300, int(os.getenv("TARGET_ORDER_TIMEOUT_SECONDS", "45"))))
    async with app.state.db.acquire(timeout=0.5) as db, db.transaction():
        await db.execute(
            """INSERT INTO orders (id, customer_id, items, state, payment_method,
                                   request_id, traceparent, tracestate, deadline_at)
               VALUES ($1, $2, $3, 'VALIDATING', $4, $5, $6, $7,
                       now() + $8::int * interval '1 second')
               ON CONFLICT (id) DO NOTHING""",
            order_id,
            payload.customer_id,
            items,
            payload.payment_method,
            trace.request_id,
            trace.traceparent,
            trace.tracestate,
            deadline,
        )
        row = await db.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    if (row["customer_id"], row["items"], row["payment_method"]) != (
        payload.customer_id,
        items,
        payload.payment_method,
    ):
        raise HTTPException(409, "idempotency_payload_changed")
    response.headers["Location"] = f"/orders/{order_id}"
    if row["state"] in TERMINAL:
        response.status_code = 200
    return Order.model_validate(dict(row))


@app.get("/orders/{order_id}", response_model=Order)
async def order_status(order_id: UUID) -> Order:
    async with app.state.db.acquire(timeout=0.5) as db:
        row = await db.fetchrow("SELECT * FROM orders WHERE id = $1", order_id)
    if row is None:
        raise HTTPException(404, "order_not_found")
    return Order.model_validate(dict(row))
