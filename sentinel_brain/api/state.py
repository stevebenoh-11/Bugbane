"""Process-wide state shared by the API routers, stored on `app.state.sentinel`."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Request, WebSocket
from starlette.requests import HTTPConnection

from sentinel_brain.api.errors import ApiError
from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import Catalog
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.correlation.graph import BlastRadius
from sentinel_brain.kb.model import KnowledgeBase
from sentinel_brain.policy.model import AuditReader, RemediationService, RemediationStore
from sentinel_brain.settings import BrainSettings
from sentinel_brain.verification.model import VerificationStore

if TYPE_CHECKING:  # incident_repo imports iso_z from here
    from sentinel_brain.db.incident_repo import IncidentRepo

BaselineState = Literal["learning", "ready"]


def _no_collectors() -> dict[str, str]:
    return {}


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class AppState:
    settings: BrainSettings
    catalog: Catalog
    store: TelemetryStore
    bus: EventBus
    collector_status: Callable[[], dict[str, str]] = _no_collectors
    started_at: datetime = field(default_factory=_utcnow)
    warmup_s: float = 180.0
    # Phase 3: None while persistence is disabled or not ready (anomaly/incident endpoints -> 503).
    repo: IncidentRepo | None = None
    # Kept fresh by the Monitor agent: service -> "INC-xxxx" of its top active incident, and the
    # blast radius of the highest-priority active incident (GET /api/services, GET /api/graph).
    open_incident_by_service: dict[str, str] = field(default_factory=dict)
    blast_radius: BlastRadius | None = None
    # Phase 4, wired by the investigation agent (GET /api/health): the LLM gateway status
    # (`ok` | `degraded` | `disabled`; None -> `unknown`) and whether RCA currently runs on the
    # deterministic fallback (None -> false).
    llm_status: Callable[[], str] | None = None
    degraded_mode: Callable[[], bool] | None = None
    # Phase 5 (None until started; endpoints then answer 503 dependency_unavailable):
    # approvals/actions/deploy/autonomy go through `remediation`; reads use `remediation_store`.
    remediation: RemediationService | None = None
    remediation_store: RemediationStore | None = None
    audit: AuditReader | None = None
    # Phase 6: knowledge base (GET /api/kb, feedback) and verifications (incident detail).
    # `verification_progress`: verification pk -> latest partial result of a running window
    # (the Verifier's progress dict), overlaid on `pending` rows; removed when it finishes.
    kb: KnowledgeBase | None = None
    verifications: VerificationStore | None = None
    verification_progress: dict[int, Mapping[str, Any]] = field(default_factory=dict)


def require_repo(state: AppState) -> IncidentRepo:
    """The incident repository, or ApiError 503 `dependency_unavailable` without persistence."""
    if state.repo is None:
        raise ApiError(
            503, "dependency_unavailable", "persistence is not available", {"component": "db"}
        )
    return state.repo


def _state_of(conn: HTTPConnection) -> AppState:
    state = getattr(conn.app.state, "sentinel", None)
    if not isinstance(state, AppState):
        raise RuntimeError("app.state.sentinel is not set: create the AppState at startup")
    return state


def get_state(request: Request) -> AppState:
    """FastAPI dependency for HTTP routes."""
    return _state_of(request)


def get_ws_state(websocket: WebSocket) -> AppState:
    """FastAPI dependency for WebSocket routes."""
    return _state_of(websocket)


def baseline_progress(state: AppState) -> tuple[BaselineState, float]:
    """Warm-up progress: time covered by the ring buffer (oldest to newest sample across the app
    services) divided by `warmup_s`, capped at 1.0. `ready` once fully covered."""
    oldest: datetime | None = None
    newest: datetime | None = None
    for spec in state.catalog.app_services():
        snaps = state.store.snapshots(spec.name)
        if not snaps:
            continue
        first, last = snaps[0].ts, snaps[-1].ts
        oldest = first if oldest is None else min(oldest, first)
        newest = last if newest is None else max(newest, last)
    if oldest is None or newest is None:
        covered = 0.0
    else:
        covered = max(0.0, (newest - oldest).total_seconds())
    progress = 1.0 if state.warmup_s <= 0 else min(1.0, covered / state.warmup_s)
    progress = round(progress, 3)
    return ("ready" if progress >= 1.0 else "learning"), progress


def iso_z(ts: datetime) -> str:
    """ISO-8601 UTC with a `Z` suffix, second precision (docs/API.md conventions). Naive = UTC."""
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
