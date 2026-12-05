"""payments: capture a payment for an order."""

from uuid import uuid4

from fastapi import APIRouter

from shoplite.context import AppContext
from shoplite.schemas import PaymentRequest, PaymentResponse


def build_router(ctx: AppContext) -> APIRouter:
    store = ctx.require_store()
    router = APIRouter(tags=["payments"])

    @router.post("/payments")
    async def capture(request: PaymentRequest) -> PaymentResponse:
        payment_id = uuid4()
        await store.create_payment(payment_id, request.order_id, request.amount_cents)
        return PaymentResponse(payment_id=payment_id, status="captured")

    return router
