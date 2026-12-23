from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from opentelemetry.trace import SpanKind

from target_app.common import authorize_internal, create_app, current_signals
from target_app.faults import FaultKind
from target_app.schemas import Payment, PaymentAmount, PaymentMethod, PaymentRequest

app = create_app("payment")
payments = APIRouter(prefix="/payments", dependencies=[Depends(authorize_internal)])


async def decide(
    order_id: UUID, amount_cents: int, status: str, method: PaymentMethod | None
) -> Payment:
    telemetry = current_signals.get()
    with telemetry.span(
        "persist payment decision", SpanKind.CLIENT, {"db.system.name": "postgresql"}
    ):
        async with app.state.db.acquire(timeout=0.5) as db, db.transaction():
            inserted = await db.fetchval(
                """INSERT INTO payments (order_id, amount_cents, status, payment_method)
                   VALUES ($1, $2, $3, $4) ON CONFLICT (order_id) DO NOTHING RETURNING true""",
                order_id,
                amount_cents,
                status,
                method,
            )
            row = await db.fetchrow("SELECT * FROM payments WHERE order_id = $1", order_id)
    if inserted and status in {"DECLINED", "CANCELLED"}:
        telemetry.payment_failures.add(1, {"outcome": status.lower()})
    if row["amount_cents"] != amount_cents or (
        method is not None and row["payment_method"] not in {None, method}
    ):
        raise HTTPException(409, "payment_payload_changed")
    return Payment.model_validate(dict(row))


@payments.put("/{order_id}", response_model=Payment)
async def process(order_id: UUID, payload: PaymentRequest, request: Request) -> Payment:
    declined = payload.payment_method == "demo-declined" or app.state.faults.is_active(
        FaultKind.PAYMENT_DECLINE
    )
    decision = await decide(
        order_id,
        payload.amount_cents,
        "DECLINED" if declined else "SUCCEEDED",
        payload.payment_method,
    )
    if decision.status == "DECLINED":
        request.state.error_type = "payment_declined"
    return decision


@payments.put("/{order_id}/cancel", response_model=Payment)
async def cancel(order_id: UUID, payload: PaymentAmount) -> Payment:
    # First durable decision wins, so a delayed payment cannot succeed after cancellation.
    return await decide(order_id, payload.amount_cents, "CANCELLED", None)


@payments.get("/{order_id}", response_model=Payment)
async def payment_status(order_id: UUID) -> Payment:
    async with app.state.db.acquire(timeout=0.5) as db:
        row = await db.fetchrow("SELECT * FROM payments WHERE order_id = $1", order_id)
    if row is None:
        raise HTTPException(404, "payment_not_found")
    return Payment.model_validate(dict(row))


app.include_router(payments)
