"""Request and response models shared by the four roles."""

from typing import Final
from uuid import UUID

from pydantic import BaseModel, Field

PRODUCT_COUNT: Final = 10
MAX_QTY: Final = 10


class ProductOut(BaseModel):
    id: int
    name: str
    price_cents: int
    stock: int


class ProductList(BaseModel):
    items: list[ProductOut]
    degraded: bool = False


class ReserveRequest(BaseModel):
    product_id: int = Field(ge=1)
    qty: int = Field(ge=1, le=MAX_QTY)


class ReserveResponse(BaseModel):
    product_id: int
    remaining: int


class OrderRequest(BaseModel):
    product_id: int = Field(ge=1)
    qty: int = Field(ge=1, le=MAX_QTY)


class OrderResponse(BaseModel):
    order_id: UUID
    status: str
    amount_cents: int
    degraded: bool


class PaymentRequest(BaseModel):
    order_id: UUID
    amount_cents: int = Field(ge=0)


class PaymentResponse(BaseModel):
    payment_id: UUID
    status: str


class CheckoutRequest(BaseModel):
    product_id: int | None = Field(default=None, ge=1)
    qty: int = Field(default=1, ge=1, le=MAX_QTY)


class CheckoutResponse(BaseModel):
    order_id: UUID | None
    status: str
    amount_cents: int | None
    degraded: bool
