"""ASGI entry point for sentinel-brain.

Startup: settings -> catalog -> DB migrate + catalog sync -> Monitor agent (detection, correlation,
incidents) -> collectors -> API routers.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel_brain import __version__
from sentinel_brain.agents.monitor import MonitorAgent
from sentinel_brain.api.anomalies import router as anomalies_router
from sentinel_brain.api.errors import install_error_handlers
from sentinel_brain.api.graph import router as graph_router
from sentinel_brain.api.health import router as health_router
from sentinel_brain.api.incidents import router as incidents_router
from sentinel_brain.api.services import router as services_router
from sentinel_brain.api.state import AppState
from sentinel_brain.api.ws import router as ws_router
from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import load_catalog
from sentinel_brain.collectors.runner import CollectorRunner, build_runner
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.db.catalog_sync import sync_catalog
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.db.migrate import upgrade_to_head
from sentinel_brain.db.session import create_engine, make_sessionmaker
from sentinel_brain.detection.config import load_detection_config
from sentinel_brain.detection.engine import DetectionEngine
from sentinel_brain.settings import BrainSettings

log = logging.getLogger("sentinel_brain")
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


@dataclass
class Runtime:
    """Resources owned by the lifespan. None when not started or not configured."""

    engine: AsyncEngine | None = None
    runner: CollectorRunner | None = None
    monitor: MonitorAgent | None = None


async def _start_db(state: AppState, runtime: Runtime) -> None:
    url = state.settings.db_url
    if not url:
        log.warning("SENTINEL_DB_URL not set: persistence and incidents disabled")
        return
    runtime.engine = create_engine(url)
    try:
        await asyncio.to_thread(upgrade_to_head, url)
        sessionmaker = make_sessionmaker(runtime.engine)
        written = await sync_catalog(sessionmaker, state.catalog)
        state.repo = IncidentRepo(sessionmaker)
        log.info("database migrated; catalog synced (%d rows written)", written)
    except Exception:
        # Keep serving telemetry without persistence; /api/health reports the db component (G15).
        log.exception("database setup failed; continuing without persistence")


async def _start_monitor(state: AppState, runtime: Runtime) -> None:
    if state.repo is None or not state.settings.collectors_enabled:
        log.warning("Monitor agent not started (needs the database and the collectors)")
        return
    engine = DetectionEngine(load_detection_config(state.settings.detection_path), state.catalog)
    runtime.monitor = MonitorAgent(
        engine=engine,
        repo=state.repo,
        catalog=state.catalog,
        store=state.store,
        bus=state.bus,
        state=state,
    )
    await runtime.monitor.start()
    log.info("Monitor agent started")


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    state: AppState = app.state.sentinel
    runtime: Runtime = app.state.runtime
    await _start_db(state, runtime)
    await _start_monitor(state, runtime)  # subscribe before the first tick
    if state.settings.collectors_enabled:
        runtime.runner = build_runner(state.settings, state.catalog, state.store, state.bus)
        state.collector_status = runtime.runner.status
        await runtime.runner.start()
        log.info("collectors started (every %.0f s)", state.settings.sample_interval_s)
    try:
        yield
    finally:
        if runtime.runner is not None:
            await runtime.runner.stop()
            await runtime.runner.aclose()
        if runtime.monitor is not None:
            await runtime.monitor.stop()
        if runtime.engine is not None:
            await runtime.engine.dispose()


def create_app(settings: BrainSettings | None = None) -> FastAPI:
    settings = settings or BrainSettings.from_env()
    logging.basicConfig(level=settings.log_level.upper(), format=LOG_FORMAT)
    # One line per Prometheus/Docker request (~20 every 5 s) drowns the brain's own logs.
    for noisy in ("httpx", "httpcore", "drain3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    state = AppState(
        settings=settings,
        catalog=load_catalog(settings.services_path),
        store=TelemetryStore(retention_s=settings.retention_s, step_s=settings.sample_interval_s),
        bus=EventBus(),
    )
    app = FastAPI(title="Sentinel Brain", version=__version__, lifespan=_lifespan)
    app.state.sentinel = state
    app.state.runtime = Runtime()
    install_error_handlers(app)
    for router in (
        health_router,
        services_router,
        graph_router,
        anomalies_router,
        incidents_router,
        ws_router,
    ):
        app.include_router(router)
    return app


app = create_app()
