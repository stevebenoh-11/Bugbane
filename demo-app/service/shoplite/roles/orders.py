"""orders: price lookup (cache → DB), stock reservation via inventory, payment via payments."""

from uuid import uuid4

from fastapi import APIRouter, HTTPException

from shoplite.cache import CacheUnavailable
from shoplite.context import AppContext
from shoplite.downstream import CircuitOpenError, DownstreamError
from shoplite.schemas import OrderRequest, OrderResponse


def build_router(ctx: AppContext) -> APIRouter:
    store = ctx.require_store()
    downstream = ctx.require_downstream()
    cache = ctx.cache
    router = APIRouter(tags=["orders"])

    async def price_of(product_id: int) -> int | None:
        if cache is not None:
            try:
                cached = await cache.get_price(product_id)
            except CacheUnavailable as exc:
                ctx.log.warning(f"price cache unavailable, using database: {exc}", target="redis")
                cached = None
            if cached is not None:
                return cached
        price = await store.get_price_cents(product_id)
        if price is not None and cache is not None:
            try:
                await cache.set_price(product_id, price)
            except CacheUnavailable as exc:
                ctx.log.warning(f"could not cache price: {exc}", target="redis")
        return price

    @router.post("/orders")
    async def create_order(request: OrderRequest) -> OrderResponse:
        price = await price_of(request.product_id)
        if price is None:
            raise HTTPException(status_code=404, detail=f"unknown product {request.product_id}")

        degraded = False
        try:
            await downstream.call(
                "inventory",
                "POST",
                "/reserve",
                {"product_id": request.product_id, "qty": request.qty},
            )
        except CircuitOpenError:
            degraded = True
            ctx.log.warning(
                "inventory circuit open, stock reservation deferred", target="inventory"
            )

        order_id = uuid4()
        amount_cents = price * request.qty
        await store.create_order(order_id, request.product_id, request.qty, amount_cents)

        try:
            await downstream.call(
                "payments",
                "POST",
                "/payments",
                {"order_id": str(order_id), "amount_cents": amount_cents},
            )
        except CircuitOpenError:
            status = "payment_deferred"
            degraded = True
        except DownstreamError:
            await store.set_order_status(order_id, "payment_failed")
            raise
        else:
            status = "paid"
        await store.set_order_status(order_id, status)
        return OrderResponse(
            order_id=order_id, status=status, amount_cents=amount_cents, degraded=degraded
        )

    return router
