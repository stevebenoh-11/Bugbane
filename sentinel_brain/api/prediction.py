"""Predicted resource exhaustion, as the incident detail and the planner see it (Phase 9, D-065).

The predictive detector (BUILD_PLAN 8.2) stores `eta_s` and the time it was computed on the
anomaly, so `AnomalyOut.exhausts_at` is an absolute deadline clients can count down to. This module
turns an incident's anomalies + actions into the detail's `prediction` block ("Predicted exhaustion
in 3m40s" / "averted: restart_service ran 3m12s before the limit") and words the planner's restart
as pre-emptive when the limit has not been reached yet.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final, Literal

from sentinel_brain.correlation.model import TERMINAL_STATES
from sentinel_brain.db.incident_repo import AnomalyOut
from sentinel_brain.detection.base import fmt_duration

PredictionStatus = Literal["active", "averted", "exhausted", "cleared"]

# Actions that remove the risk of a predicted memory exhaustion on their target service.
PREEMPTIVE_ACTIONS: Final = frozenset(
    {"restart_service", "increase_memory_limit", "scale_out", "rollback_deployment"}
)
_SIGNAL_RESOURCE: Final[dict[str, str]] = {"mem_mb": "memory", "mem_pct": "memory"}


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def resource_of(signal: str) -> str:
    return _SIGNAL_RESOURCE.get(signal, "disk" if signal.startswith("disk") else signal)


def predicted_anomaly(
    anomalies: Sequence[AnomalyOut], service: str | None = None
) -> AnomalyOut | None:
    """The incident's prediction: open ones first, then the newest; on `service` when given."""
    found = [
        a
        for a in anomalies
        if a.kind == "predicted" and a.exhausts_at and (service is None or a.service == service)
    ]
    if not found:
        return None
    return max(found, key=lambda a: (a.ended_at is None, a.started_at, a.id))


def _preempting_action(
    actions: Sequence[Mapping[str, Any]], service: str, deadline: datetime, since: datetime
) -> tuple[Mapping[str, Any], datetime] | None:
    """The first succeeded catalog action on `service` that ran between the prediction and the
    deadline, with the time it finished (else started)."""
    best: tuple[Mapping[str, Any], datetime] | None = None
    for action in actions:
        params = action.get("params")
        target = params.get("service") if isinstance(params, Mapping) else None
        if action.get("state") != "succeeded" or target != service:
            continue
        if action.get("action_id") not in PREEMPTIVE_ACTIONS:
            continue
        at = _parse(action.get("finished_at")) or _parse(action.get("started_at"))
        if at is None or at < since or at > deadline:
            continue
        if best is None or at < best[1]:
            best = (action, at)
    return best


def _exhausted(anomalies: Sequence[AnomalyOut], service: str, since: datetime) -> bool:
    """An OOM kill of `service` after the prediction."""
    for a in anomalies:
        started = _parse(a.started_at)
        if (
            a.service == service
            and a.detector == "event"
            and "oom" in a.explanation.lower()
            and started is not None
            and started >= since
        ):
            return True
    return False


def prediction_out(
    anomalies: Sequence[AnomalyOut],
    actions: Sequence[Mapping[str, Any]],
    state: str,
    now: datetime,
    root_service: str | None = None,
) -> dict[str, Any] | None:
    """The incident detail's `prediction` block, or None when no anomaly was predicted."""
    a = predicted_anomaly(anomalies, root_service) or predicted_anomaly(anomalies)
    if a is None or a.exhausts_at is None:
        return None
    deadline = _parse(a.exhausts_at)
    since = _parse(a.started_at)
    if deadline is None or since is None:
        return None
    status: PredictionStatus
    preempt = _preempting_action(actions, a.service, deadline, since)
    if preempt is not None:
        status = "averted"
    elif _exhausted(anomalies, a.service, since):
        status = "exhausted"
    elif a.ended_at is None and state not in TERMINAL_STATES:
        status = "active"
    else:
        status = "cleared"
    remaining = max(0.0, (deadline - now).total_seconds())
    out: dict[str, Any] = {
        "anomaly_id": a.id,
        "service": a.service,
        "signal": a.signal,
        "resource": resource_of(a.signal),
        "status": status,
        "eta_s": a.eta_s,
        "exhausts_at": a.exhausts_at,
        "remaining_s": round(remaining, 1) if status == "active" else None,
        "limit": a.threshold,
        "predicted_at": a.started_at,
        "explanation": a.explanation,
        "preempted_by": None,
        "preempted_action": None,
        "preempted_at": None,
        "margin_s": None,
    }
    if preempt is not None:
        action, at = preempt
        out["preempted_by"] = action.get("id")
        out["preempted_action"] = action.get("action_id")
        out["preempted_at"] = _iso(at)
        out["margin_s"] = round((deadline - at).total_seconds(), 1)
    return out


def preemptive_reason(
    cands: Sequence[tuple[str, dict[str, Any], str]],
    anomalies: Sequence[AnomalyOut],
    root: str,
    now: datetime,
) -> list[tuple[str, dict[str, Any], str]]:
    """Planner candidates with the restart worded as pre-emptive while an open prediction on
    `root` has not reached its limit; otherwise `cands` unchanged."""
    a = predicted_anomaly(anomalies, root)
    deadline = _parse(a.exhausts_at) if a is not None else None
    if a is None or a.ended_at is not None or deadline is None or deadline <= now:
        return list(cands)
    left = fmt_duration((deadline - now).total_seconds())
    resource = resource_of(a.signal)
    out: list[tuple[str, dict[str, Any], str]] = []
    for action_id, params, why in cands:
        if action_id == "restart_service" and params.get("service") == root:
            why = (
                f"pre-emptive restart: {root} {resource} limit predicted in ~{left} ({a.id}); "
                "restarting now frees it before the limit is hit"
            )
        out.append((action_id, params, why))
    return out
