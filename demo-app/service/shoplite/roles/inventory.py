"""inventory: product catalog and stock reservation."""

from fastapi import APIRouter, HTTPException

from shoplite.context import AppContext
from shoplite.schemas import ProductList, ProductOut, ReserveRequest, ReserveResponse


def build_router(ctx: AppContext) -> APIRouter:
    store = ctx.require_store()
    router = APIRouter(tags=["inventory"])

    @router.get("/products")
    async def list_products() -> ProductList:
        products = await store.list_products()
        return ProductList(
            items=[
                ProductOut(id=p.id, name=p.name, price_cents=p.price_cents, stock=p.stock)
                for p in products
            ]
        )

    @router.post("/reserve")
    async def reserve(request: ReserveRequest) -> ReserveResponse:
        remaining = await store.reserve(request.product_id, request.qty)
        if remaining is None:
            raise HTTPException(
                status_code=409, detail=f"product {request.product_id} is out of stock or unknown"
            )
        return ReserveResponse(product_id=request.product_id, remaining=remaining)

    return router
