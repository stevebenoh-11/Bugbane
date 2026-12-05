"""/admin/circuit: manual circuit breakers.

Driven by Sentinel's isolate_service action, through the executor.
"""

import hmac
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from shoplite.context import AppContext


class CircuitChange(BaseModel):
    state: Literal["open", "close"]


class CircuitState(BaseModel):
    target: str
    state: Literal["open", "closed"]


def build_router(ctx: AppContext) -> APIRouter:
    async def require_admin_token(
        x_admin_token: Annotated[str | None, Header()] = None,
    ) -> None:
        if x_admin_token is None or not hmac.compare_digest(
            x_admin_token.encode(), ctx.settings.admin_token.encode()
        ):
            raise HTTPException(status_code=401, detail="invalid admin token")

    router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin_token)])

    @router.get("/circuit")
    async def list_circuits() -> dict[str, str]:
        return ctx.breakers.snapshot()

    @router.post("/circuit/{target}")
    async def change_circuit(target: str, change: CircuitChange) -> CircuitState:
        if target not in ctx.breakers.targets:
            raise HTTPException(
                status_code=404, detail=f"{target} is not a downstream of {ctx.settings.service}"
            )
        is_open = change.state == "open"
        ctx.breakers.set_open(target, is_open)
        ctx.log.warning(
            f"circuit breaker for {target} {'opened' if is_open else 'closed'}", target=target
        )
        return CircuitState(target=target, state="open" if is_open else "closed")

    return router
