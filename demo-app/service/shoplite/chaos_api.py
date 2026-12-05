"""POST /chaos/*: fault injection.

404 unless CHAOS_ENABLED=true; 401 without a valid X-Chaos-Token.
"""

import hmac
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel

from shoplite.context import AppContext

LogLevelName = Literal["INFO", "WARNING", "ERROR"]
CRASH_LOG_LINE = "fatal: unrecoverable worker state, exiting"


class FaultResponse(BaseModel):
    fault: str
    params: dict[str, float | int | str]


def build_router(ctx: AppContext) -> APIRouter:
    async def require_chaos_token(
        x_chaos_token: Annotated[str | None, Header()] = None,
    ) -> None:
        if not ctx.settings.chaos_enabled:
            raise HTTPException(status_code=404, detail="Not Found")
        if x_chaos_token is None or not hmac.compare_digest(
            x_chaos_token.encode(), ctx.settings.chaos_token.encode()
        ):
            raise HTTPException(status_code=401, detail="invalid chaos token")

    router = APIRouter(prefix="/chaos", tags=["chaos"], dependencies=[Depends(require_chaos_token)])

    @router.post("/memory-leak")
    async def memory_leak(
        mb_per_s: Annotated[float, Query(gt=0, le=50)] = 0.5,
    ) -> FaultResponse:
        ctx.chaos.start_memory_leak(mb_per_s)
        return FaultResponse(fault="memory_leak", params={"mb_per_s": mb_per_s})

    @router.post("/cpu-burn")
    async def cpu_burn(
        cores: Annotated[int, Query(ge=1, le=4)] = 1,
        seconds: Annotated[int, Query(ge=1, le=600)] = 60,
    ) -> FaultResponse:
        ctx.chaos.start_cpu_burn(cores, seconds)
        return FaultResponse(fault="cpu_burn", params={"cores": cores, "seconds": seconds})

    @router.post("/latency")
    async def latency(
        ms: Annotated[int, Query(ge=0, le=10_000)] = 500,
        pct: Annotated[float, Query(ge=0, le=100)] = 100,
    ) -> FaultResponse:
        ctx.chaos.set_latency(ms, pct)
        return FaultResponse(fault="latency", params={"ms": ms, "pct": pct})

    @router.post("/error-rate")
    async def error_rate(pct: Annotated[float, Query(ge=0, le=100)] = 30) -> FaultResponse:
        ctx.chaos.set_error_rate(pct)
        return FaultResponse(fault="error_rate", params={"pct": pct})

    @router.post("/crash")
    async def crash() -> FaultResponse:
        ctx.log.error(CRASH_LOG_LINE)
        ctx.chaos.schedule_crash()
        return FaultResponse(fault="crash", params={})

    @router.post("/db-pool-exhaust")
    async def db_pool_exhaust() -> FaultResponse:
        if ctx.store is None:
            raise HTTPException(
                status_code=409, detail=f"{ctx.settings.service} has no database pool"
            )
        await ctx.chaos.exhaust_pool(ctx.store)
        return FaultResponse(fault="db_pool_exhaust", params={})

    @router.post("/log-inject")
    async def log_inject(
        text: Annotated[str, Query(min_length=1, max_length=500)],
        level: LogLevelName = "ERROR",
        count: Annotated[int, Query(ge=1, le=50)] = 1,
    ) -> FaultResponse:
        numeric_level = logging.getLevelNamesMapping()[level]
        for _ in range(count):
            ctx.log.emit(numeric_level, text)
        return FaultResponse(fault="log_inject", params={"level": level, "count": count})

    @router.post("/reset")
    async def reset() -> FaultResponse:
        await ctx.chaos.reset(ctx.store)
        return FaultResponse(fault="reset", params={})

    @router.get("/status")
    async def status() -> dict[str, object]:
        return ctx.chaos.status()

    return router
