"""Shared builders for the Phase 2 API/graph tests (not a test module itself)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI

from sentinel_brain.api.errors import install_error_handlers
from sentinel_brain.api.graph import router as graph_router
from sentinel_brain.api.services import router as services_router
from sentinel_brain.api.state import AppState
from sentinel_brain.api.ws import router as ws_router
from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import Catalog, load_catalog
from sentinel_brain.collectors.model import (
    ContainerSample,
    DockerPoll,
    EdgeSample,
    PromPoll,
    PromServiceSample,
)
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.settings import DEFAULT_SERVICES_PATH, BrainSettings

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
APP_SERVICES = ("gateway", "orders", "payments", "inventory")
INFRA = ("shop-db", "redis")


def catalog() -> Catalog:
    return load_catalog(DEFAULT_SERVICES_PATH)


def settings() -> BrainSettings:
    return BrainSettings(
        db_url=None,
        prometheus_url="http://prometheus:9090",
        docker_url="http://docker-socket-proxy:2375",
        services_path=DEFAULT_SERVICES_PATH,
        collectors_enabled=False,
    )


def container(service: str, **kw: object) -> ContainerSample:
    base: dict[str, object] = {
        "service": service,
        "container": f"sentinel-{service}-1",
        "container_id": f"id-{service}",
        "version": "v1" if service in APP_SERVICES else None,
        "running": True,
        "health": "healthy",
        "restarts": 0,
        "cpu_pct": 7.53,
        "mem_mb": 80.14,
        "mem_pct": 31.27,
    }
    base.update(kw)
    return ContainerSample(**base)  # type: ignore[arg-type]


def prom_sample(
    service: str,
    *,
    rps: float | None = 12.444,
    p95_ms: float | None = 84.04,
    error_rate: float | None = 0.00213,
    db_pool_in_use: float | None = 2.0,
) -> PromServiceSample:
    return PromServiceSample(
        service, rps=rps, p95_ms=p95_ms, error_rate=error_rate, db_pool_in_use=db_pool_in_use
    )


def record(
    store: TelemetryStore,
    ts: datetime,
    *,
    prom: Mapping[str, PromServiceSample] | None = None,
    containers: Iterable[ContainerSample] | None = None,
    edges: Iterable[EdgeSample] = (),
) -> None:
    """Record one Prometheus + Docker poll and merge it (healthy defaults for everything)."""
    if prom is None:
        prom = {name: prom_sample(name) for name in APP_SERVICES}
    if containers is None:
        containers = [container(name) for name in (*APP_SERVICES, *INFRA)]
    store.record_prom(PromPoll(ts=ts, services=prom, edges=tuple(edges)))
    store.record_docker(DockerPoll(ts=ts, containers=tuple(containers)))
    store.merge(ts, expected=APP_SERVICES)


def fill(store: TelemetryStore, n: int, *, start: datetime = T0, step_s: float = 5.0) -> datetime:
    """Record `n` healthy samples `step_s` apart; returns the last timestamp."""
    ts = start
    for i in range(n):
        ts = start + timedelta(seconds=step_s * i)
        record(store, ts)
    return ts


def make_state(
    store: TelemetryStore | None = None,
    *,
    bus: EventBus | None = None,
    warmup_s: float = 180.0,
) -> AppState:
    return AppState(
        settings=settings(),
        catalog=catalog(),
        store=store if store is not None else TelemetryStore(),
        bus=bus if bus is not None else EventBus(),
        started_at=T0,
        warmup_s=warmup_s,
    )


def make_app(state: AppState) -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(services_router)
    app.include_router(graph_router)
    app.include_router(ws_router)
    app.state.sentinel = state
    return app
