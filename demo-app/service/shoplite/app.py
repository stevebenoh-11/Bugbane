"""App factory.

Common endpoints, the role's router, chaos and admin routers, metrics and logging middleware.
"""

import logging
import os
import random
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Final

import httpx
from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from shoplite import admin, chaos_api
from shoplite.cache import PriceCache, RedisPriceCache
from shoplite.chaos import ChaosState
from shoplite.context import AppContext
from shoplite.downstream import (
    TRACE_HEADER,
    CircuitBreakers,
    CircuitOpenError,
    DnsRoundRobinResolver,
    Downstream,
    DownstreamError,
    Resolver,
    trace_id_var,
)
from shoplite.eventlog import EventLog
from shoplite.faults import InjectedFailure, build_fault_dependency, route_of
from shoplite.metrics import Metrics, create_metrics
from shoplite.roles import gateway, inventory, orders, payments
from shoplite.settings import Role, Settings
from shoplite.store import PostgresStore, Store, StoreUnavailable

QUIET_PREFIXES: Final = ("/health", "/metrics")
PASSTHROUGH_STATUSES: Final = frozenset({404, 409})
MAX_DOWNSTREAM_CONNECTIONS: Final = 200

ROLE_ROUTERS: Final[Mapping[Role, Callable[[AppContext], APIRouter]]] = {
    "gateway": gateway.build_router,
    "orders": orders.build_router,
    "payments": payments.build_router,
    "inventory": inventory.build_router,
}


def create_app(
    settings: Settings,
    *,
    store: Store | None = None,
    cache: PriceCache | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Resolver | None = None,
    rng: random.Random | None = None,
    exit_fn: Callable[[int], object] = os._exit,
    leak_tick_s: float = 1.0,
    crash_delay_s: float = 0.2,
) -> FastAPI:
    """Build one ShopLite service. Real dependencies are created from settings unless injected."""
    metrics = create_metrics(settings.version, settings.bug_mode)
    log = EventLog(metrics.log_messages)
    rng = rng or random.Random()
    store = store or _default_store(settings, metrics)
    cache = cache or _default_cache(settings, metrics)
    breakers = CircuitBreakers(settings.downstreams)
    downstream = None
    if settings.downstreams:
        client = httpx.AsyncClient(
            transport=transport,
            timeout=settings.downstream_timeout_s,
            limits=httpx.Limits(max_connections=MAX_DOWNSTREAM_CONNECTIONS),
        )
        downstream = Downstream(client, resolver or DnsRoundRobinResolver(), breakers, metrics, log)
    if store is not None:
        pool = store
        metrics.db_pool_in_use.set_function(lambda: float(pool.pool_in_use()))
        metrics.db_pool_size.set_function(lambda: float(pool.pool_size()))
    chaos = ChaosState(
        metrics, rng, exit_fn=exit_fn, leak_tick_s=leak_tick_s, crash_delay_s=crash_delay_s
    )
    ctx = AppContext(
        settings=settings,
        metrics=metrics,
        log=log,
        chaos=chaos,
        breakers=breakers,
        rng=rng,
        store=store,
        cache=cache,
        downstream=downstream,
    )

    app = FastAPI(
        title=f"ShopLite {settings.service}", version=settings.version, lifespan=_lifespan(ctx)
    )
    _install_middleware(app, ctx)
    _install_exception_handlers(app, ctx)
    app.include_router(_common_router(ctx))
    app.include_router(chaos_api.build_router(ctx))
    app.include_router(admin.build_router(ctx))
    app.include_router(
        ROLE_ROUTERS[settings.service](ctx),
        dependencies=[Depends(build_fault_dependency(ctx))],
    )
    return app


def _default_store(settings: Settings, metrics: Metrics) -> Store | None:
    if not settings.uses_db or settings.db_dsn is None:
        return None
    return PostgresStore(
        settings.db_dsn,
        settings.db_pool_size,
        record=lambda status: metrics.dependency_calls.labels("shop-db", status).inc(),
    )


def _default_cache(settings: Settings, metrics: Metrics) -> PriceCache | None:
    if not settings.uses_cache or settings.redis_url is None:
        return None
    return RedisPriceCache(
        settings.redis_url,
        record=lambda status: metrics.dependency_calls.labels("redis", status).inc(),
    )


def _lifespan(ctx: AppContext) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
        if ctx.store is not None:
            await ctx.store.connect()
        ctx.log.info(f"{ctx.settings.service} {ctx.settings.version} started")
        try:
            yield
        finally:
            await ctx.chaos.reset(ctx.store)
            if ctx.downstream is not None:
                await ctx.downstream.aclose()
            if ctx.cache is not None:
                await ctx.cache.close()
            if ctx.store is not None:
                await ctx.store.close()

    return lifespan


def _common_router(ctx: AppContext) -> APIRouter:
    router = APIRouter()

    @router.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": ctx.settings.service, "version": ctx.settings.version}

    @router.get("/metrics")
    async def metrics() -> Response:
        return Response(generate_latest(ctx.metrics.registry), media_type=CONTENT_TYPE_LATEST)

    return router


def _install_middleware(app: FastAPI, ctx: AppContext) -> None:
    @app.middleware("http")
    async def observe(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        trace_id = request.headers.get(TRACE_HEADER) or uuid.uuid4().hex[:16]
        token = trace_id_var.set(trace_id)
        started = time.perf_counter()
        ctx.metrics.in_flight.inc()
        try:
            response = await call_next(request)
        except Exception as exc:  # last-resort guard: never let a request crash the worker
            ctx.log.error(
                f"unhandled exception in request handler: {exc!r}",
                route=route_of(request),
                trace_id=trace_id,
            )
            response = JSONResponse({"detail": "internal server error"}, status_code=500)
        finally:
            ctx.metrics.in_flight.dec()
            trace_id_var.reset(token)

        # The router has filled scope["route"] by now: label by template, never by raw path.
        route = route_of(request)
        elapsed_s = time.perf_counter() - started
        ctx.metrics.requests.labels(route, request.method, str(response.status_code)).inc()
        ctx.metrics.latency.labels(route).observe(elapsed_s)
        if not request.url.path.startswith(QUIET_PREFIXES):
            failed = response.status_code >= 500
            ctx.log.emit(
                logging.ERROR if failed else logging.INFO,
                "request failed" if failed else "request completed",
                trace_id=trace_id,
                route=route,
                method=request.method,
                status=response.status_code,
                latency_ms=round(elapsed_s * 1000, 1),
            )
        response.headers[TRACE_HEADER] = trace_id
        return response


def _install_exception_handlers(app: FastAPI, ctx: AppContext) -> None:
    async def on_injected_failure(request: Request, exc: Exception) -> Response:
        if not isinstance(exc, InjectedFailure):
            raise exc
        ctx.log.error(exc.log_line, route=route_of(request))
        detail = "database unavailable" if exc.status == 503 else "internal server error"
        return JSONResponse({"detail": detail}, status_code=exc.status)

    async def on_store_unavailable(_request: Request, exc: Exception) -> Response:
        ctx.log.error(f"database unavailable: {exc}", target="shop-db")
        return JSONResponse({"detail": "database unavailable"}, status_code=503)

    async def on_downstream_error(_request: Request, exc: Exception) -> Response:
        if not isinstance(exc, DownstreamError):
            raise exc
        if exc.status in PASSTHROUGH_STATUSES:
            status = exc.status
        else:
            status = 504 if exc.status == 504 else 502
        return JSONResponse({"detail": f"{exc.target} failed ({exc.status})"}, status_code=status)

    async def on_circuit_open(_request: Request, exc: Exception) -> Response:
        return JSONResponse({"detail": str(exc)}, status_code=503)

    app.add_exception_handler(InjectedFailure, on_injected_failure)
    app.add_exception_handler(StoreUnavailable, on_store_unavailable)
    app.add_exception_handler(DownstreamError, on_downstream_error)
    app.add_exception_handler(CircuitOpenError, on_circuit_open)
