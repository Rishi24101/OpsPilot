from uuid import UUID

import asyncpg  # type: ignore[import-untyped]
from fastapi import APIRouter, Depends, HTTPException, Query

from target_app.common import authorize_internal, create_app
from target_app.schemas import (
    SKU,
    ItemList,
    Product,
    ProductCreate,
    ProductDetails,
    Reservation,
    Restock,
)

app = create_app("product")
inventory = APIRouter(prefix="/reservations", dependencies=[Depends(authorize_internal)])


def product_response(row: asyncpg.Record | None) -> Product:
    if row is None:
        raise HTTPException(404, "product_not_found")
    return Product.model_validate(dict(row))


@app.get("/products", response_model=list[Product])
async def catalogue(
    limit: int = Query(50, ge=1, le=100), after: SKU | None = None
) -> list[Product]:
    async with app.state.db.acquire(timeout=0.5) as db:
        rows = await db.fetch(
            "SELECT * FROM products WHERE sku > $1 ORDER BY sku LIMIT $2", after or "", limit
        )
    return [product_response(row) for row in rows]


@app.post("/products", response_model=Product, status_code=201)
async def create_product(payload: ProductCreate) -> Product:
    async with app.state.db.acquire(timeout=0.5) as db:
        row = await db.fetchrow(
            """INSERT INTO products (sku, name, price_cents, available)
               VALUES ($1, $2, $3, $4) ON CONFLICT (sku) DO NOTHING RETURNING *""",
            payload.sku,
            payload.name,
            payload.price_cents,
            payload.available,
        )
    if row is None:
        raise HTTPException(409, "sku_already_exists")
    return product_response(row)


@app.get("/products/{sku}", response_model=Product)
async def product(sku: SKU) -> Product:
    async with app.state.db.acquire(timeout=0.5) as db:
        return product_response(await db.fetchrow("SELECT * FROM products WHERE sku = $1", sku))


@app.put("/products/{sku}", response_model=Product)
async def update_product(sku: SKU, payload: ProductDetails) -> Product:
    async with app.state.db.acquire(timeout=0.5) as db:
        return product_response(
            await db.fetchrow(
                "UPDATE products SET name = $2, price_cents = $3, updated_at = now() WHERE sku = $1 RETURNING *",
                sku,
                payload.name,
                payload.price_cents,
            )
        )


@app.post("/products/{sku}/inventory", response_model=Product)
async def restock(sku: SKU, payload: Restock) -> Product:
    async with app.state.db.acquire(timeout=0.5) as db:
        try:
            row = await db.fetchrow(
                """UPDATE products SET available = available + $2, updated_at = now()
                   WHERE sku = $1 RETURNING *""",
                sku,
                payload.quantity,
            )
        except asyncpg.CheckViolationError as exc:
            raise HTTPException(409, "inventory_limit") from exc
    return product_response(row)


async def snapshot(db: asyncpg.Connection, order_id: UUID, state: str) -> Reservation:
    items = await db.fetch(
        """SELECT sku, quantity, unit_price_cents FROM reservation_items
           WHERE order_id = $1 ORDER BY sku""",
        order_id,
    )
    return Reservation.model_validate(
        {"order_id": order_id, "state": state, "items": [dict(item) for item in items]}
    )


@inventory.put("/{order_id}", response_model=Reservation)
async def reserve(order_id: UUID, payload: ItemList) -> Reservation:
    items = payload.model_dump()["items"]
    async with app.state.db.acquire(timeout=0.5) as db, db.transaction():
        inserted = await db.fetchval(
            """INSERT INTO reservations (order_id, state, request_items)
               VALUES ($1, 'RESERVED', $2) ON CONFLICT (order_id) DO NOTHING RETURNING true""",
            order_id,
            items,
        )
        if not inserted:
            old = await db.fetchrow(
                "SELECT * FROM reservations WHERE order_id = $1 FOR UPDATE", order_id
            )
            if old["request_items"] and old["request_items"] != items:
                raise HTTPException(409, "reservation_payload_changed")
            return await snapshot(db, order_id, old["state"])
        rows = await db.fetch(
            "SELECT * FROM products WHERE sku = ANY($1::text[]) ORDER BY sku FOR UPDATE",
            [item.sku for item in payload.items],
        )
        products = {row["sku"]: row for row in rows}
        if any(
            item.sku not in products or products[item.sku]["available"] < item.quantity
            for item in payload.items
        ):
            await db.execute(
                "UPDATE reservations SET state = 'UNAVAILABLE' WHERE order_id = $1", order_id
            )
            return await snapshot(db, order_id, "UNAVAILABLE")

        await db.executemany(
            "UPDATE products SET available = available - $2, reserved = reserved + $2, updated_at = now() WHERE sku = $1",
            [(item.sku, item.quantity) for item in payload.items],
        )
        await db.executemany(
            """INSERT INTO reservation_items (order_id, sku, quantity, unit_price_cents)
               VALUES ($1, $2, $3, $4)""",
            [
                (order_id, item.sku, item.quantity, products[item.sku]["price_cents"])
                for item in payload.items
            ],
        )
        return await snapshot(db, order_id, "RESERVED")


@inventory.put("/{order_id}/commit", response_model=Reservation)
async def commit_reservation(order_id: UUID) -> Reservation:
    async with app.state.db.acquire(timeout=0.5) as db, db.transaction():
        state = await db.fetchval(
            "SELECT state FROM reservations WHERE order_id = $1 FOR UPDATE", order_id
        )
        if state not in {"RESERVED", "COMMITTED"}:
            raise HTTPException(409, "reservation_cannot_be_committed")
        if state == "RESERVED":
            lines = await snapshot(db, order_id, state)
            await db.executemany(
                "UPDATE products SET reserved = reserved - $2, updated_at = now() WHERE sku = $1",
                [(item.sku, item.quantity) for item in lines.items],
            )
            await db.execute(
                "UPDATE reservations SET state = 'COMMITTED', updated_at = now() WHERE order_id = $1",
                order_id,
            )
        return await snapshot(db, order_id, "COMMITTED")


@inventory.put("/{order_id}/release", response_model=Reservation)
async def release(order_id: UUID) -> Reservation:
    async with app.state.db.acquire(timeout=0.5) as db, db.transaction():
        # Tombstone blocks any delayed reservation request after compensation.
        await db.execute(
            """INSERT INTO reservations (order_id, state, request_items) VALUES ($1, 'RELEASED', '[]')
               ON CONFLICT (order_id) DO NOTHING""",
            order_id,
        )
        state = await db.fetchval(
            "SELECT state FROM reservations WHERE order_id = $1 FOR UPDATE", order_id
        )
        if state == "COMMITTED":
            raise HTTPException(409, "reservation_already_committed")
        if state == "RESERVED":
            lines = await snapshot(db, order_id, state)
            await db.executemany(
                "UPDATE products SET available = available + $2, reserved = reserved - $2, updated_at = now() WHERE sku = $1",
                [(item.sku, item.quantity) for item in lines.items],
            )
        if state != "RELEASED":
            await db.execute(
                "UPDATE reservations SET state = 'RELEASED', updated_at = now() WHERE order_id = $1",
                order_id,
            )
        return await snapshot(db, order_id, "RELEASED")


app.include_router(inventory)
