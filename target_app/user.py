from uuid import UUID, uuid4

from fastapi import HTTPException

from target_app.common import create_app
from target_app.schemas import Customer, CustomerCreate, CustomerProfile

app = create_app("user")


@app.post("/customers", response_model=Customer, status_code=201)
async def register(payload: CustomerCreate) -> Customer:
    async with app.state.db.acquire(timeout=0.5) as db:
        row = await db.fetchrow(
            """INSERT INTO customers (id, email, display_name)
               VALUES ($1, $2, $3) ON CONFLICT (email) DO NOTHING RETURNING *""",
            uuid4(),
            payload.email,
            payload.display_name,
        )
    if row is None:
        raise HTTPException(409, "email_already_registered")
    return Customer.model_validate(dict(row))


@app.get("/customers/{customer_id}", response_model=Customer)
async def customer(customer_id: UUID) -> Customer:
    async with app.state.db.acquire(timeout=0.5) as db:
        row = await db.fetchrow("SELECT * FROM customers WHERE id = $1", customer_id)
    if row is None:
        raise HTTPException(404, "customer_not_found")
    return Customer.model_validate(dict(row))


@app.patch("/customers/{customer_id}", response_model=Customer)
async def update_profile(customer_id: UUID, payload: CustomerProfile) -> Customer:
    async with app.state.db.acquire(timeout=0.5) as db:
        row = await db.fetchrow(
            """UPDATE customers SET display_name = $2, updated_at = now()
               WHERE id = $1 RETURNING *""",
            customer_id,
            payload.display_name,
        )
    if row is None:
        raise HTTPException(404, "customer_not_found")
    return Customer.model_validate(dict(row))


@app.get("/customers/{customer_id}/exists")
async def exists(customer_id: UUID) -> dict[str, bool]:
    async with app.state.db.acquire(timeout=0.5) as db:
        found = await db.fetchval(
            "SELECT EXISTS (SELECT 1 FROM customers WHERE id = $1)", customer_id
        )
    return {"exists": bool(found)}
