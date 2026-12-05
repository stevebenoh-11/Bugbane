"""ASGI entry point for sentinel-brain.

Startup: settings -> catalog -> DB migrate + catalog sync (+ remediation store, audit chain) -> LLM
gateway -> Remediation agent (policy engine, executor client) -> Investigation agent (evidence, LLM
RCA, grounding, fallback; CONCLUSIVE -> remediation) -> Monitor agent (detection, correlation,
incidents) -> collectors -> API routers (JWT auth, D-045).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from sentinel_brain import __version__
from sentinel_brain.agents.investigation import InvestigationAgent
from sentinel_brain.agents.monitor import MonitorAgent
from sentinel_brain.agents.remediation import RemediationAgent
from sentinel_brain.api.actions import router as actions_router
from sentinel_brain.api.anomalies import router as anomalies_router
from sentinel_brain.api.approvals import router as approvals_router
from sentinel_brain.api.ask import router as ask_router
from sentinel_brain.api.audit import router as audit_router
from sentinel_brain.api.auth import log_auth_mode
from sentinel_brain.api.auth import router as auth_router
from sentinel_brain.api.chaos import LAB_ATTR
from sentinel_brain.api.chaos import router as chaos_router
from sentinel_brain.api.cost import router as cost_router
from sentinel_brain.api.deploy import router as deploy_router
from sentinel_brain.api.errors import install_error_handlers
from sentinel_brain.api.evaluation import router as eval_router
from sentinel_brain.api.graph import router as graph_router
from sentinel_brain.api.health import router as health_router
from sentinel_brain.api.incidents import router as incidents_router
from sentinel_brain.api.kb import router as kb_router
from sentinel_brain.api.remediation_common import action_out, approval_out
from sentinel_brain.api.security import APP_STATE_ATTR as SECURITY_EVENTS_ATTR
from sentinel_brain.api.security import SqlSecurityEvents
from sentinel_brain.api.security import router as security_router
from sentinel_brain.api.services import router as services_router
from sentinel_brain.api.settings import router as settings_router
from sentinel_brain.api.state import AppState
from sentinel_brain.api.ws import router as ws_router
from sentinel_brain.audit.log import HashChainAuditLog
from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import load_catalog
from sentinel_brain.collectors.runner import CollectorRunner, build_runner
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.correlation.changes import ChangeTracker
from sentinel_brain.db.catalog_sync import sync_catalog
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.db.migrate import upgrade_to_head
from sentinel_brain.db.remediation_repo import RemediationRepo
from sentinel_brain.db.session import create_engine, make_sessionmaker
from sentinel_brain.db.verification_repo import VerificationRepo
from sentinel_brain.detection.config import load_detection_config
from sentinel_brain.detection.engine import DetectionEngine
from sentinel_brain.investigation.trace import RepoTraceSink
from sentinel_brain.kb.repo import KBRepo
from sentinel_brain.llm.client import LLMClient
from sentinel_brain.llm.factory import build_gateway
from sentinel_brain.llm.gateway import LLMCallRecord
from sentinel_brain.policy.config import load_policy_config
from sentinel_brain.policy.engine import RulePolicyEngine
from sentinel_brain.policy.executor_client import HttpExecutorClient
from sentinel_brain.policy.model import AutonomyMode
from sentinel_brain.settings import BrainSettings
from sentinel_brain.verification.verifier import StoreVerifier

log = logging.getLogger("sentinel_brain")
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


@dataclass
class Runtime:
    """Resources owned by the lifespan. None when not started or not configured."""

    engine: AsyncEngine | None = None
    runner: CollectorRunner | None = None
    monitor: MonitorAgent | None = None
    gateway: LLMClient | None = None
    investigation: InvestigationAgent | None = None
    remediation: RemediationAgent | None = None
    executor: HttpExecutorClient | None = None
    audit: HashChainAuditLog | None = None
    sessionmaker: async_sessionmaker[AsyncSession] | None = None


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
        state.remediation_store = RemediationRepo(sessionmaker)
        state.verifications = VerificationRepo(sessionmaker)
        state.kb = KBRepo(sessionmaker)
        runtime.sessionmaker = sessionmaker
        runtime.audit = HashChainAuditLog(sessionmaker)
        state.audit = runtime.audit
        log.info("database migrated; catalog synced (%d rows written)", written)
    except Exception:
        # Keep serving telemetry without persistence; /api/health reports the db component (G15).
        log.exception("database setup failed; continuing without persistence")


def _start_llm(state: AppState, runtime: Runtime) -> None:
    repo = state.repo

    async def record(rec: LLMCallRecord) -> None:
        if repo is not None:
            await repo.record_llm_call(rec, datetime.now(UTC))

    runtime.gateway = build_gateway(state.settings, recorder=record)
    gateway = runtime.gateway
    state.llm_status = lambda: gateway.status  # build_gateway logs provider, models and status


async def _start_monitor(state: AppState, runtime: Runtime) -> None:
    if state.repo is None or not state.settings.collectors_enabled:
        log.warning("Monitor agent not started (needs the database and the collectors)")
        return
    tracker = ChangeTracker()
    on_created = None
    if runtime.gateway is not None:
        runtime.investigation = InvestigationAgent(
            gateway=runtime.gateway,
            repo=state.repo,
            catalog=state.catalog,
            store=state.store,
            bus=state.bus,
            tracker=tracker,
            trace=RepoTraceSink(state.repo, state.bus),
        )
        investigation = runtime.investigation
        remediation = await _start_remediation(state, runtime, tracker)
        if remediation is not None:
            investigation.on_diagnosed = remediation.schedule
        state.degraded_mode = lambda: investigation.degraded_mode
        on_created = investigation.schedule
    engine = DetectionEngine(load_detection_config(state.settings.detection_path), state.catalog)
    runtime.monitor = MonitorAgent(
        engine=engine,
        repo=state.repo,
        catalog=state.catalog,
        store=state.store,
        bus=state.bus,
        state=state,
        tracker=tracker,
        on_incident_created=on_created,
    )
    await runtime.monitor.start()
    log.info("Monitor agent started (investigation %s)", "on" if on_created else "off")


async def _start_remediation(
    state: AppState, runtime: Runtime, tracker: ChangeTracker
) -> RemediationAgent | None:
    """Policy engine + executor client + audit chain + Remediation agent (Phase 5) with the
    Verifier and the knowledge base (Phase 6)."""
    settings = state.settings
    if state.repo is None or state.remediation_store is None or runtime.audit is None:
        return None
    engine = RulePolicyEngine(load_policy_config(settings.policy_path))
    if settings.executor_shared_secret:
        runtime.executor = HttpExecutorClient(
            settings.executor_url, settings.executor_shared_secret
        )
    else:
        log.warning("EXECUTOR_SHARED_SECRET not set: actions are planned but never executed")
    mode: AutonomyMode = "auto"
    if settings.autonomy_mode in ("off", "suggest"):
        mode = "off" if settings.autonomy_mode == "off" else "suggest"
    agent = RemediationAgent(
        repo=state.repo,
        store=state.remediation_store,
        engine=engine,
        executor=runtime.executor,
        audit=runtime.audit,
        bus=state.bus,
        catalog=state.catalog,
        telemetry=state.store,
        tracker=tracker,
        trace=RepoTraceSink(state.repo, state.bus),
        approval_json=lambda row: approval_out(row).model_dump(mode="json"),
        action_json=lambda row: action_out(row).model_dump(mode="json"),
        default_autonomy=mode,
        approval_ttl_s=settings.approval_ttl_s,
        ticket_ttl_s=settings.ticket_ttl_s,
        verifier=StoreVerifier(state.store, state.catalog),
        verifications=state.verifications,
        kb=state.kb,
        progress=state.verification_progress,
    )
    await agent.start()
    await runtime.audit.append(
        "system", "brain.started", {"autonomy_mode": (await agent.autonomy()).mode}
    )
    runtime.remediation = agent
    state.remediation = agent
    log.info(
        "Remediation agent started (executor %s, autonomy %s)",
        "on" if runtime.executor else "off",
        (await agent.autonomy()).mode,
    )
    return agent


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    state: AppState = app.state.sentinel
    runtime: Runtime = app.state.runtime
    await _start_db(state, runtime)
    if runtime.sessionmaker is not None:  # Security events read the evidence and audit tables.
        setattr(app.state, SECURITY_EVENTS_ATTR, SqlSecurityEvents(runtime.sessionmaker))
    _start_llm(state, runtime)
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
        if runtime.investigation is not None:
            await runtime.investigation.stop()
        if runtime.remediation is not None:
            await runtime.remediation.stop()
        if runtime.executor is not None:
            await runtime.executor.aclose()
        if runtime.gateway is not None:
            await runtime.gateway.aclose()
        lab = getattr(app.state, LAB_ATTR, None)  # built lazily by the first chaos call
        if lab is not None:
            await lab.aclose()
        if runtime.engine is not None:
            await runtime.engine.dispose()


def create_app(settings: BrainSettings | None = None) -> FastAPI:
    settings = settings or BrainSettings.from_env()
    logging.basicConfig(level=settings.log_level.upper(), format=LOG_FORMAT)
    log_auth_mode(settings)
    # One line per Prometheus/Docker request (~20 every 5 s) drowns the brain's own logs.
    for noisy in ("httpx", "httpx2", "httpcore", "anthropic", "drain3"):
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
        auth_router,
        services_router,
        graph_router,
        anomalies_router,
        incidents_router,
        ask_router,
        cost_router,
        approvals_router,
        actions_router,
        settings_router,
        deploy_router,
        audit_router,
        kb_router,
        chaos_router,
        security_router,
        eval_router,
        ws_router,
    ):
        app.include_router(router)
    return app


app = create_app()
