"""GET /api/services and GET /api/services/{name}/metrics (contract in docs/API.md)."""

from __future__ import annotations

import re
from typing import Annotated, Final

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from sentinel_brain.api.auth import require_viewer
from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.state import AppState, BaselineState, baseline_progress, get_state, iso_z
from sentinel_brain.catalog import Criticality, ServiceSpec
from sentinel_brain.collectors.model import SIGNALS, ServiceHealth, ServiceSnapshot, Signal
from sentinel_brain.correlation.graph import NodeStatus, derive_status, round_or_none

# Decimal places per signal in API output.
SIGNAL_DIGITS: Final[dict[Signal, int]] = {
    "rps": 2,
    "p95_ms": 1,
    "error_rate": 4,
    "cpu_pct": 1,
    "mem_pct": 1,
    "mem_mb": 1,
    "restarts": 0,
    "db_pool_in_use": 0,
}
# Baselines keep two more digits than the raw values (a std of 0.00004 must not become 0.0).
BASELINE_EXTRA_DIGITS: Final = 2

MIN_WINDOW_S: Final = 60
MAX_WINDOW_S: Final = 1800  # ring-buffer retention
DEFAULT_WINDOW: Final = "15m"
_WINDOW_RE: Final = re.compile(r"^(\d{1,5})([sm])$")


class SloOut(BaseModel):
    latency_p95_ms: float
    error_rate: float


class ServiceMetrics(BaseModel):
    rps: float | None = None
    p95_ms: float | None = None
    error_rate: float | None = None
    cpu_pct: float | None = None
    mem_pct: float | None = None
    mem_mb: float | None = None
    restarts: int | None = None
    db_pool_in_use: int | None = None
    health: ServiceHealth = "unknown"


class ServiceItem(BaseModel):
    name: str
    criticality: Criticality
    owner: str
    version: str | None
    replicas: int
    status: NodeStatus
    slo: SloOut
    metrics: ServiceMetrics
    open_incident_id: str | None = None
    updated_at: str | None


class BaselineInfo(BaseModel):
    state: BaselineState
    progress: float


class ServicesResponse(BaseModel):
    items: list[ServiceItem]
    total: int
    baseline: BaselineInfo


class SignalStats(BaseModel):
    mean: float
    std: float


class MetricsResponse(BaseModel):
    service: str
    window_s: int
    step_s: int | float
    series: dict[str, list[tuple[str, float | None]]]
    baseline: dict[str, SignalStats | None]


def _value(snap: ServiceSnapshot, signal: Signal) -> float | None:
    return round_or_none(snap.get(signal), SIGNAL_DIGITS[signal])


def _int_value(snap: ServiceSnapshot, signal: Signal) -> int | None:
    value = _value(snap, signal)
    return None if value is None else int(value)


def _metrics(snap: ServiceSnapshot | None) -> ServiceMetrics:
    if snap is None:
        return ServiceMetrics()
    return ServiceMetrics(
        rps=_value(snap, "rps"),
        p95_ms=_value(snap, "p95_ms"),
        error_rate=_value(snap, "error_rate"),
        cpu_pct=_value(snap, "cpu_pct"),
        mem_pct=_value(snap, "mem_pct"),
        mem_mb=_value(snap, "mem_mb"),
        restarts=_int_value(snap, "restarts"),
        db_pool_in_use=_int_value(snap, "db_pool_in_use"),
        health=snap.health,
    )


def _item(
    spec: ServiceSpec, snap: ServiceSnapshot | None, open_incident_id: str | None = None
) -> ServiceItem:
    slo = spec.slo
    if slo is None:  # catalog validation guarantees an SLO for kind=service
        raise ValueError(f"service {spec.name!r} has no slo")
    return ServiceItem(
        name=spec.name,
        criticality=spec.criticality,
        owner=spec.owner,
        version=snap.version if snap else None,
        replicas=snap.replicas if snap else 0,
        status=derive_status(spec, snap),
        slo=SloOut(latency_p95_ms=slo.latency_p95_ms, error_rate=slo.error_rate),
        metrics=_metrics(snap),
        open_incident_id=open_incident_id,
        updated_at=iso_z(snap.ts) if snap else None,
    )


def build_service_items(state: AppState) -> list[ServiceItem]:
    """One item per catalog app service (kind=service), in catalog order. `open_incident_id` comes
    from `state.open_incident_by_service` (kept fresh by the Monitor agent)."""
    return [
        _item(spec, state.store.latest(spec.name), state.open_incident_by_service.get(spec.name))
        for spec in state.catalog.app_services()
    ]


def parse_window(window: str) -> int:
    """`90s`, `1m`, `15m`, ... -> seconds, bounded to [1m, 30m]; ApiError 400 otherwise."""
    match = _WINDOW_RE.fullmatch(window.strip())
    seconds = 0
    if match:
        seconds = int(match.group(1)) * (60 if match.group(2) == "m" else 1)
    if not MIN_WINDOW_S <= seconds <= MAX_WINDOW_S:
        raise ApiError(
            400,
            "bad_request",
            f"window must be between 1m and 30m (e.g. 90s, 15m), got {window!r}",
            {"window": window},
        )
    return seconds


_SIGNAL_BY_NAME: Final[dict[str, Signal]] = {s: s for s in SIGNALS}


def parse_signals(signals: str | None) -> list[Signal]:
    """Comma-separated signal names in request order, de-duplicated (default: all signals);
    ApiError 400 on an unknown name."""
    requested = list(dict.fromkeys(s.strip() for s in (signals or "").split(",") if s.strip()))
    if not requested:
        return list(SIGNALS)
    unknown = [s for s in requested if s not in _SIGNAL_BY_NAME]
    if unknown:
        raise ApiError(
            400,
            "bad_request",
            f"unknown signal(s): {', '.join(unknown)}",
            {"unknown": unknown, "allowed": list(SIGNALS)},
        )
    return [_SIGNAL_BY_NAME[s] for s in requested]


def _stats(state: AppState, name: str, signal: Signal, window_s: int) -> SignalStats | None:
    """Mean/std over the same window; None with fewer than two values."""
    stats = state.store.baseline(name, signal, window_s)
    if stats is None:
        return None
    digits = SIGNAL_DIGITS[signal] + BASELINE_EXTRA_DIGITS
    mean = round_or_none(stats.mean, digits)
    std = round_or_none(stats.std, digits)
    if mean is None or std is None:
        return None
    return SignalStats(mean=mean, std=std)


router = APIRouter(prefix="/api", tags=["services"], dependencies=[Depends(require_viewer)])

StateDep = Annotated[AppState, Depends(get_state)]


@router.get("/services", response_model=ServicesResponse)
async def list_services(state: StateDep) -> ServicesResponse:
    items = build_service_items(state)
    baseline_state, progress = baseline_progress(state)
    return ServicesResponse(
        items=items,
        total=len(items),
        baseline=BaselineInfo(state=baseline_state, progress=progress),
    )


@router.get("/services/{name}/metrics", response_model=MetricsResponse)
async def service_metrics(
    name: str,
    state: StateDep,
    window: str = DEFAULT_WINDOW,
    signals: str | None = None,
) -> MetricsResponse:
    spec = state.catalog.get(name)
    if spec is None or spec.kind != "service":
        raise ApiError(404, "not_found", f"unknown service {name!r}", {"service": name})
    window_s = parse_window(window)
    wanted = parse_signals(signals)
    store = state.store
    snaps = store.snapshots(name, window_s)
    series: dict[str, list[tuple[str, float | None]]] = {}
    baseline: dict[str, SignalStats | None] = {}
    for signal in wanted:
        series[signal] = [(iso_z(s.ts), _value(s, signal)) for s in snaps]
        baseline[signal] = _stats(state, name, signal, window_s)
    step = store.step_s
    return MetricsResponse(
        service=name,
        window_s=window_s,
        step_s=int(step) if float(step).is_integer() else step,
        series=series,
        baseline=baseline,
    )
