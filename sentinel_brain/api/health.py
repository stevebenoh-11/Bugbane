"""GET /api/health: component status of the control plane (contract in docs/API.md)."""

from __future__ import annotations

import logging
from typing import Literal, cast

from fastapi import APIRouter, Request
from pydantic import BaseModel

from sentinel_brain import __version__
from sentinel_brain.api.state import AppState, baseline_progress
from sentinel_brain.db.session import ping

log = logging.getLogger(__name__)

OverallStatus = Literal["ok", "degraded", "down"]
ComponentStatus = Literal["ok", "degraded", "down", "disabled", "unknown"]

_RANK: dict[str, int] = {"down": 3, "degraded": 2, "unknown": 1, "ok": 0, "disabled": 0}


class Baseline(BaseModel):
    state: Literal["learning", "ready"]
    progress: float


class HealthResponse(BaseModel):
    status: OverallStatus
    version: str
    components: dict[str, ComponentStatus]
    degraded_mode: bool = False
    baseline: Baseline | None = None


def as_component(value: str | None) -> ComponentStatus:
    return cast(ComponentStatus, value) if value in _RANK else "unknown"


def llm_component(state: AppState) -> ComponentStatus:
    """`ok` | `degraded` (circuit open / budget spent) | `disabled` (`LLM_PROVIDER=none`);
    `unknown` before the gateway is wired or when it cannot report."""
    if state.llm_status is None:
        return "unknown"
    try:
        return as_component(state.llm_status())
    except Exception:
        log.exception("llm status callback failed")
        return "unknown"


def degraded_mode(state: AppState) -> bool:
    if state.degraded_mode is None:
        return False
    try:
        return bool(state.degraded_mode())
    except Exception:
        log.exception("degraded_mode callback failed")
        return False


def worst(*values: ComponentStatus) -> ComponentStatus:
    return max(values, key=lambda v: _RANK[v]) if values else "unknown"


def overall(components: dict[str, ComponentStatus]) -> OverallStatus:
    """`unknown` (e.g. collectors before their first sample) does not degrade the overall status."""
    return "degraded" if any(v in ("degraded", "down") for v in components.values()) else "ok"


router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health", response_model=HealthResponse, response_model_exclude_none=True)
async def get_health(request: Request) -> HealthResponse:
    components: dict[str, ComponentStatus] = {"brain": "ok"}
    baseline: Baseline | None = None
    degraded = False
    state = getattr(request.app.state, "sentinel", None)
    if isinstance(state, AppState):
        engine = getattr(getattr(request.app.state, "runtime", None), "engine", None)
        if not state.settings.db_url:
            components["db"] = "disabled"
        elif engine is None:
            components["db"] = "unknown"
        else:
            components["db"] = "ok" if await ping(engine) else "down"
        if state.settings.collectors_enabled:
            status = state.collector_status()
            components["prometheus"] = as_component(status.get("prometheus"))
            components["collectors"] = worst(
                *(as_component(status.get(k)) for k in ("docker", "events", "logs"))
            )
        else:
            components["prometheus"] = components["collectors"] = "disabled"
        components["llm"] = llm_component(state)
        degraded = degraded_mode(state)
        phase, progress = baseline_progress(state)
        baseline = Baseline(state=phase, progress=progress)
    return HealthResponse(
        status=overall(components),
        version=__version__,
        components=components,
        degraded_mode=degraded,
        baseline=baseline,
    )
