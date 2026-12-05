"""gateway: the public API. Serves degraded responses when a downstream circuit is open."""

from typing import Annotated

from fastapi import APIRouter, Body

from shoplite.context import AppContext
from shoplite.downstream import CircuitOpenError
from shoplite.schemas import (
    PRODUCT_COUNT,
    CheckoutRequest,
    CheckoutResponse,
    OrderResponse,
    ProductList,
)


def build_router(ctx: AppContext) -> APIRouter:
    downstream = ctx.require_downstream()
    router = APIRouter(prefix="/api", tags=["gateway"])

    @router.get("/products")
    async def products() -> ProductList:
        try:
            data = await downstream.call("inventory", "GET", "/products")
        except CircuitOpenError:
            return ProductList(items=[], degraded=True)
        return ProductList.model_validate(data)

    # GET is accepted too, so `curl localhost:8080/api/checkout` works for smoke tests (D-028).
    @router.api_route("/checkout", methods=["GET", "POST"])
    async def checkout(
        body: Annotated[CheckoutRequest | None, Body()] = None,
    ) -> CheckoutResponse:
        request = body or CheckoutRequest()
        product_id = request.product_id or ctx.rng.randint(1, PRODUCT_COUNT)
        try:
            data = await downstream.call(
                "orders", "POST", "/orders", {"product_id": product_id, "qty": request.qty}
            )
        except CircuitOpenError:
            return CheckoutResponse(
                order_id=None, status="accepted_offline", amount_cents=None, degraded=True
            )
        order = OrderResponse.model_validate(data)
        return CheckoutResponse(
            order_id=order.order_id,
            status=order.status,
            amount_cents=order.amount_cents,
            degraded=order.degraded,
        )

    return router
