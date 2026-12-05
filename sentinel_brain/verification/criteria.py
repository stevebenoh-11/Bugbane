"""Pre-action baselines and per-action success criteria (BUILD_PLAN 8.7, D-006).

Baseline
    Per service and signal: mean and population std of the store's samples in
    `[end - BASELINE_LOOKBACK_S, end)`. `end` is the incident start minus `BASELINE_GUARD_S` when
    the caller knows it, otherwise `now - BASELINE_GUARD_S`: detection needs ~15 s of persistence
    and the pipeline (investigate -> diagnose -> plan) a few more, so the most recent 2 min before
    the action are treated as "incident" and left out. Fallback when that window has fewer than two
    values (brain just started): every sample before `end`. Still nothing: no baseline, and the
    criterion falls back to the service's SLO. Baseline-relative targets are always capped by the
    SLO, so a baseline polluted by the incident can never make the check more lenient than the SLO.

Criteria per action (targets are resolved to absolute numbers here; `t` = target service =
`params["service"]`, else the incident's root service):

    restart_service, increase_memory_limit
        t p95 <= max(1.2x baseline, baseline + 20 ms) (<= SLO); t error rate <= max(1%, 1.5x
        baseline) (<= SLO); t healthy; t memory slope <= 0.2 MB/s (the leak must not come back).
    rollback_deployment, deploy, flush_cache (flush_cache has no params: t = root service)
        the same without the memory slope.
    scale_out, scale_in
        t p95 <= SLO; t error rate <= SLO; t healthy. Traffic usually stays high after a surge, so
        the goal is "back under the SLO", not "back to baseline".
    isolate_service (D-006)
        the user-facing upstream (catalog `user_facing`, i.e. gateway), not the isolated service:
        upstream p95 <= SLO; upstream error rate <= SLO; upstream healthy.
    unisolate_service
        upstream p95/error rate <= SLO and healthy, plus t healthy and t p95/error rate <= SLO.
    notify_oncall
        nothing to verify (no criteria): it changes nothing in the runtime. `needs_verification()`
        is False; the Remediation agent should not treat it as a fix.

"No new critical anomaly on the service" (8.7) is not observable from the telemetry store; the
Remediation agent checks it separately.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, Final

from sentinel_brain.catalog import Catalog
from sentinel_brain.collectors.model import Signal
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.verification.model import Criterion, PreAction

BASELINE_LOOKBACK_S: Final = 600.0
BASELINE_GUARD_S: Final = 120.0
BASELINE_SIGNALS: Final[tuple[Signal, ...]] = (
    "rps",
    "p95_ms",
    "error_rate",
    "cpu_pct",
    "mem_mb",
    "mem_pct",
)

P95_FACTOR: Final = 1.2
P95_FLOOR_MS: Final = 20.0  # baseline + 20 ms at least: 1.2x of a 10 ms baseline is just noise
ERROR_FACTOR: Final = 1.5
ERROR_FLOOR: Final = 0.01
MEM_SLOPE_STEEP_MB_S: Final = 0.2  # S1 leaks 0.5 MB/s; a healthy process stays well below

NO_VERIFY_ACTIONS: Final = frozenset({"notify_oncall"})
_MEMORY_ACTIONS: Final = frozenset({"restart_service", "increase_memory_limit"})
_SLO_ACTIONS: Final = frozenset({"scale_out", "scale_in"})


def needs_verification(action_id: str) -> bool:
    """False for actions that change nothing to verify (notify_oncall)."""
    return action_id not in NO_VERIFY_ACTIONS


# ---- baselines ----------------------------------------------------------------------------------


def _mean_std(values: Sequence[float]) -> tuple[float, float] | None:
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / len(values)
    return mean, math.sqrt(var)


def baseline_end(
    now: datetime, *, incident_start: datetime | None = None, guard_s: float = BASELINE_GUARD_S
) -> datetime:
    """Exclusive end of the baseline window (see the module docstring)."""
    ref = incident_start if incident_start is not None and incident_start < now else now
    return ref - timedelta(seconds=guard_s)


def service_baseline(
    store: TelemetryStore,
    service: str,
    end: datetime,
    *,
    lookback_s: float = BASELINE_LOOKBACK_S,
    signals: Iterable[Signal] = BASELINE_SIGNALS,
) -> dict[str, tuple[float, float]]:
    """signal -> (mean, std) over `[end - lookback_s, end)`, falling back to everything before
    `end`; signals with fewer than two values are left out."""
    before = [s for s in store.snapshots(service) if s.ts < end]
    start = end - timedelta(seconds=lookback_s)
    window = [s for s in before if s.ts >= start]
    out: dict[str, tuple[float, float]] = {}
    for signal in signals:
        for snaps in (window, before):
            vals = [v for s in snaps if (v := s.get(signal)) is not None]
            stats = _mean_std(vals)
            if stats is not None:
                out[signal] = stats
                break
    return out


# ---- criteria -----------------------------------------------------------------------------------


def target_service(params: Mapping[str, Any], root_service: str) -> str:
    svc = params.get("service")
    return svc if isinstance(svc, str) and svc else root_service


def upstream_service(catalog: Catalog, exclude: str) -> str | None:
    """The user-facing service that protects users (gateway), other than `exclude`."""
    return next(
        (s.name for s in catalog.app_services() if s.user_facing and s.name != exclude), None
    )


def _ms(v: float) -> str:
    return f"{v:.1f} ms"


def _pct(v: float) -> str:
    return f"{v * 100:.1f}%"


def _slo(catalog: Catalog, service: str) -> tuple[float | None, float | None]:
    spec = catalog.get(service)
    if spec is None or spec.slo is None:
        return None, None
    return spec.slo.latency_p95_ms, spec.slo.error_rate


def p95_criterion(
    service: str, baseline: tuple[float, float] | None, slo_ms: float | None, *, slo_only: bool
) -> Criterion | None:
    rel = None
    if baseline is not None and not slo_only:
        mean = baseline[0]
        rel = max(P95_FACTOR * mean, mean + P95_FLOOR_MS)
    if rel is not None and (slo_ms is None or rel <= slo_ms):
        target = round(rel, 1)
        return Criterion(
            service, "p95_ms", "<=", target, f"{service} p95 ≤ 1.2\u00d7 baseline ({_ms(target)})"
        )
    if slo_ms is None:
        return None
    return Criterion(
        service, "p95_ms", "<=", round(slo_ms, 1), f"{service} p95 ≤ SLO ({_ms(slo_ms)})"
    )


def error_criterion(
    service: str, baseline: tuple[float, float] | None, slo_err: float | None, *, slo_only: bool
) -> Criterion:
    if not slo_only:
        rel = max(ERROR_FLOOR, ERROR_FACTOR * baseline[0]) if baseline is not None else ERROR_FLOOR
        if slo_err is None or rel <= slo_err:
            target = round(rel, 4)
            rule = "max(1%, 1.5\u00d7 baseline)" if baseline is not None else "1%"
            return Criterion(
                service,
                "error_rate",
                "<=",
                target,
                f"{service} error rate ≤ {rule} ({_pct(target)})",
            )
    limit = slo_err if slo_err is not None else ERROR_FLOOR
    return Criterion(
        service, "error_rate", "<=", round(limit, 4), f"{service} error rate ≤ SLO ({_pct(limit)})"
    )


def health_criterion(service: str) -> Criterion:
    return Criterion(service, "health", "==", "healthy", f"{service} healthy")


def mem_slope_criterion(service: str) -> Criterion:
    return Criterion(
        service,
        "mem_slope",
        "<=",
        MEM_SLOPE_STEEP_MB_S,
        f"{service} memory not climbing (slope ≤ {MEM_SLOPE_STEEP_MB_S} MB/s)",
    )


def _service_set(
    service: str, pre: PreAction, catalog: Catalog, *, slo_only: bool
) -> list[Criterion]:
    base = pre.baseline.get(service, {})
    slo_ms, slo_err = _slo(catalog, service)
    out: list[Criterion] = []
    p95 = p95_criterion(service, base.get("p95_ms"), slo_ms, slo_only=slo_only)
    if p95 is not None:
        out.append(p95)
    out.append(error_criterion(service, base.get("error_rate"), slo_err, slo_only=slo_only))
    out.append(health_criterion(service))
    return out


def build_criteria(
    action_id: str,
    params: Mapping[str, Any],
    root_service: str,
    pre: PreAction,
    catalog: Catalog,
) -> list[Criterion]:
    """Per-action criteria with absolute targets (table in the module docstring)."""
    if action_id in NO_VERIFY_ACTIONS:
        return []
    target = target_service(params, root_service)
    if action_id in ("isolate_service", "unisolate_service"):
        upstream = upstream_service(catalog, target)
        if upstream is not None:
            out = _service_set(upstream, pre, catalog, slo_only=True)
            if action_id == "unisolate_service":
                out += _service_set(target, pre, catalog, slo_only=True)
            return out
        # No user-facing upstream in the catalog: verify the service itself against its SLO.
        return _service_set(target, pre, catalog, slo_only=True)
    out = _service_set(target, pre, catalog, slo_only=action_id in _SLO_ACTIONS)
    if action_id in _MEMORY_ACTIONS:
        out.append(mem_slope_criterion(target))
    return out


def criteria_json(criteria: Sequence[Criterion]) -> list[dict[str, Any]]:
    """Criteria before evaluation (`observed`/`passed` null), for a pending verification row."""
    return [
        {
            "label": c.label,
            "service": c.service,
            "signal": c.signal,
            "op": c.op,
            "target": c.target,
            "observed": None,
            "passed": None,
        }
        for c in criteria
    ]
