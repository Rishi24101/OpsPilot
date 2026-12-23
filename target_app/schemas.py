from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
SKU = Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]{1,40}$")]
PaymentMethod = Literal["demo-approved", "demo-declined"]
MAX_AMOUNT = 10_000_000_000


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CustomerProfile(Payload):
    display_name: Name


class CustomerCreate(CustomerProfile):
    email: str = Field(max_length=255, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value


class Customer(CustomerCreate):
    id: UUID
    created_at: datetime
    updated_at: datetime


class ProductDetails(Payload):
    name: Name
    price_cents: int = Field(ge=1, le=10_000_000)


class ProductCreate(ProductDetails):
    sku: SKU
    available: int = Field(ge=0, le=1_000_000_000)


class Product(ProductCreate):
    reserved: int
    created_at: datetime
    updated_at: datetime


class Restock(Payload):
    quantity: int = Field(ge=1, le=1_000_000)


class Item(Payload):
    sku: SKU
    quantity: int = Field(ge=1, le=100)


class ItemList(Payload):
    items: list[Item] = Field(min_length=1, max_length=10)

    @field_validator("items")
    @classmethod
    def canonical_items(cls, items: list[Item]) -> list[Item]:
        if len({item.sku for item in items}) != len(items):
            raise ValueError("Each SKU may appear once.")
        return sorted(items, key=lambda item: item.sku)


class PricedItem(Item):
    unit_price_cents: int


class Reservation(BaseModel):
    order_id: UUID
    state: Literal["RESERVED", "COMMITTED", "RELEASED", "UNAVAILABLE"]
    items: list[PricedItem]


class PaymentAmount(Payload):
    amount_cents: int = Field(ge=1, le=MAX_AMOUNT)


class PaymentRequest(PaymentAmount):
    payment_method: PaymentMethod


class Payment(BaseModel):
    order_id: UUID
    amount_cents: int
    status: Literal["SUCCEEDED", "DECLINED", "CANCELLED"]
    created_at: datetime


class OrderCreate(ItemList):
    customer_id: UUID
    payment_method: PaymentMethod = "demo-approved"


class Order(BaseModel):
    id: UUID
    customer_id: UUID
    items: list[Item]
    priced_items: list[PricedItem] | None
    state: Literal[
        "VALIDATING", "RESERVING", "PAYING", "FINALIZING", "RELEASING", "CONFIRMED", "REJECTED"
    ]
    total_cents: int | None
    error_code: str | None
    created_at: datetime
    updated_at: datetime
