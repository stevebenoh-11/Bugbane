"""Deterministic incident assessment (BUILD_PLAN 8.3): ranked root candidates with reasons,
category, title, severity and the 0-100 prioritization score. Also the LLM-free fallback.

Root-candidate score = 0.45*downstream + 0.35*earliest + 0.20*change:
  downstream  1.0 if no other anomalous service is (transitively) called by it, else
              1 - below/n (below = anomalous services downstream of it, n = anomalous services)
  earliest    1.0 for the earliest first anomaly, decaying linearly to 0 over 120 s
  change      1.0 for a deploy/version change within the window, 0.7 for die/oom/restart
Priority = 35*severity + 25*criticality(root) + 20*blast_radius + 20*user_facing.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Final

from sentinel_brain.catalog import CRITICALITY_WEIGHT, Catalog
from sentinel_brain.correlation.callgraph import CallGraph
from sentinel_brain.correlation.model import (
    AnomalyRef,
    Category,
    ChangeEvent,
    ChangeKind,
    IncidentAssessment,
    RootCandidate,
)
from sentinel_brain.detection.base import fmt_duration
from sentinel_brain.detection.model import SEVERITY_RANK, Severity

W_DOWNSTREAM: Final = 0.45
W_EARLIEST: Final = 0.35
W_CHANGE: Final = 0.20
EARLIEST_DECAY_S: Final = 120.0
CONTAINER_CHANGE_SCORE: Final = 0.7

SEVERITY_WEIGHT: Final[dict[Severity, float]] = {"critical": 1.0, "warning": 0.6, "info": 0.3}
UNKNOWN_CRITICALITY_WEIGHT: Final = 0.25
P_SEVERITY: Final = 35.0
P_CRITICALITY: Final = 25.0
P_BLAST: Final = 20.0
P_USER_FACING: Final = 20.0

MAX_TITLE_CHARS: Final = 120

DEPLOY_KINDS: Final[frozenset[ChangeKind]] = frozenset({"deploy", "version_change"})
CONTAINER_KINDS: Final[frozenset[ChangeKind]] = frozenset({"die", "oom", "restart"})
CRASH_KINDS: Final[frozenset[ChangeKind]] = frozenset({"die", "oom"})
RESOURCE_SIGNALS: Final = frozenset({"mem_mb", "mem_pct", "cpu_pct"})
ERROR_SIGNALS: Final = frozenset({"error_rate", "error_budget"})
LATENCY_SIGNALS: Final = frozenset({"p95_ms"})
ESCALATING_DETECTORS: Final = frozenset({"slo", "burn_rate"})


def _is_error(signal: str) -> bool:
    return signal in ERROR_SIGNALS or signal.startswith("log:")


def _duration(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds < 120:
        return f"{round(seconds)}s"
    return f"{int(seconds // 60)}m"


def _latest_change(
    service: str,
    changes: Sequence[ChangeEvent],
    kinds: Collection[ChangeKind],
    now: datetime,
    window_s: float,
) -> ChangeEvent | None:
    found = [
        c
        for c in changes
        if c.service == service and c.kind in kinds and (now - c.ts).total_seconds() <= window_s
    ]
    return max(found, key=lambda c: c.ts) if found else None


def _container_reason(change: ChangeEvent) -> str:
    if change.kind == "die":
        return f"container died ({change.detail})"
    if change.kind == "oom":
        return "container OOM-killed"
    return "container restarted"


def _rank(
    first: dict[str, datetime],
    graph: CallGraph,
    changes: Sequence[ChangeEvent],
    now: datetime,
    window_s: float,
) -> tuple[RootCandidate, ...]:
    services = sorted(first)
    n = len(services)
    reference = min(services, key=lambda s: (first[s], s))
    t0 = first[reference]
    scored: list[tuple[float, datetime, str, tuple[str, ...]]] = []
    for service in services:
        below = sorted(t for t in services if graph.is_downstream_of(t, service))
        downstream = 1.0 - len(below) / n
        delta = (first[service] - t0).total_seconds()
        earliest = max(0.0, 1.0 - delta / EARLIEST_DECAY_S)
        reasons: list[str] = []
        if below:
            reasons.append(f"upstream of anomalous {', '.join(below)}")
        elif n > 1:
            reasons.append(f"downstream-most of {n} anomalous services")
        else:
            reasons.append("only anomalous service")
        if delta <= 0:
            reasons.append("earliest anomaly")
        else:
            reasons.append(f"first anomaly +{_duration(delta)} after {reference}")
        change = 0.0
        deploy = _latest_change(service, changes, DEPLOY_KINDS, now, window_s)
        if deploy is not None:
            change = 1.0
            ago = _duration((now - deploy.ts).total_seconds())
            reasons.append(f"recent deploy {deploy.detail} ({ago} ago)")
        else:
            event = _latest_change(service, changes, CONTAINER_KINDS, now, window_s)
            if event is not None:
                change = CONTAINER_CHANGE_SCORE
                reasons.append(_container_reason(event))
        score = round(W_DOWNSTREAM * downstream + W_EARLIEST * earliest + W_CHANGE * change, 3)
        scored.append((score, first[service], service, tuple(reasons)))
    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    return tuple(
        RootCandidate(service=service, rank=rank, score=score, reasons=reasons)
        for rank, (score, _, service, reasons) in enumerate(scored, start=1)
    )


def _severity(anomalies: Sequence[AnomalyRef], catalog: Catalog) -> Severity:
    severity = max((a.severity for a in anomalies), key=SEVERITY_RANK.__getitem__)
    for a in anomalies:
        spec = catalog.get(a.service)
        if (
            a.detector in ESCALATING_DETECTORS
            and spec is not None
            and spec.criticality == "critical"
        ):
            return "critical"
    return severity


def _resource(signals: Collection[str]) -> str:
    if any(s.startswith("mem") for s in signals):
        return "memory"
    if "cpu_pct" in signals:
        return "CPU"
    if "db_pool_in_use" in signals:
        return "connection pool"
    return "resource"


def _symptom(signals: Collection[str]) -> str:
    errors = any(_is_error(s) for s in signals)
    latency = bool(LATENCY_SIGNALS & set(signals))
    if errors and latency:
        return "errors and latency degradation"
    if errors:
        return "errors"
    if latency:
        return "latency degradation"
    if RESOURCE_SIGNALS & set(signals):
        return f"high {_resource(signals)} usage"
    if "db_pool_in_use" in signals:
        return "connection pool pressure"
    if "rps" in signals:
        return "traffic anomaly"
    if "health" in signals:
        return "health check failures"
    if "container" in signals:
        return "container failure"
    return "anomaly"


def _crashed_before(
    predictive: Sequence[AnomalyRef],
    crash: ChangeEvent | None,
    container: Sequence[AnomalyRef],
) -> bool:
    """True when the container died before the first predicted-exhaustion anomaly."""
    predicted_at = min(a.started_at for a in predictive)
    if crash is not None and crash.ts < predicted_at:
        return True
    return any(a.started_at < predicted_at for a in container)


def _predicted_title(root: str, predictive: Sequence[AnomalyRef], crash: ChangeEvent | None) -> str:
    """`orders memory exhaustion predicted in ~3m40s` (the soonest ETA of the open predictions,
    else the last one computed); an OOM or a non-zero exit after the prediction says so."""
    name = _resource({a.signal for a in predictive})
    if crash is not None and crash.kind == "oom":
        return f"{root} {name} exhausted (OOM-killed after a predicted exhaustion)"
    if crash is not None and crash.kind == "die" and crash.detail != "exit 0":
        return f"{root} crashed ({crash.detail}) after a predicted {name} exhaustion"
    open_etas = [a.eta_s for a in predictive if a.eta_s is not None and a.is_open]
    etas = open_etas or [a.eta_s for a in predictive if a.eta_s is not None]
    if not etas:
        return f"{root} {name} exhaustion predicted"
    return f"{root} {name} exhaustion predicted in ~{fmt_duration(min(etas))}"


def _cap(title: str) -> str:
    return title if len(title) <= MAX_TITLE_CHARS else title[: MAX_TITLE_CHARS - 1] + "…"


def _classify(
    root: str,
    anomalies: Sequence[AnomalyRef],
    others: Sequence[str],
    catalog: Catalog,
    changes: Sequence[ChangeEvent],
    now: datetime,
    window_s: float,
) -> tuple[Category, str]:
    """(category, title): the first matching rule wins."""
    mine = [a for a in anomalies if a.service == root]
    signals = {a.signal for a in mine}
    spec = catalog.get(root)

    crash = _latest_change(root, changes, CRASH_KINDS, now, window_s)
    container = [a for a in mine if a.detector == "event" and a.signal == "container"]
    predictive = [a for a in mine if a.detector == "predictive"]
    # A predicted exhaustion stays the diagnosis when the container stops *after* the prediction:
    # that stop is the pre-emptive restart (or the OOM the prediction warned about), not a new
    # crash (D-065). A crash that came first keeps the crash rule.
    if predictive and not _crashed_before(predictive, crash, container):
        return "resource_exhaustion", _predicted_title(root, predictive, crash)
    if crash is not None or container:
        if crash is None:
            return "crash", f"{root} crashed"
        detail = crash.detail if crash.kind == "die" else "out of memory"
        return "crash", f"{root} crashed ({detail})"

    resource = [a for a in mine if a.signal in RESOURCE_SIGNALS]
    if len(resource) * 2 > len(mine):
        return "resource_exhaustion", f"{root} {_resource(signals)} exhaustion"

    deploy = _latest_change(root, changes, DEPLOY_KINDS, now, window_s)
    errors = any(_is_error(s) for s in signals)
    if deploy is not None and (errors or LATENCY_SIGNALS & signals):
        symptom = "errors" if errors else "latency degradation"
        return "bad_deployment", f"{root} {symptom} after deploy {deploy.detail}"

    if "db_pool_in_use" in signals:
        return "db_issue", f"{root} database connection pool exhausted"
    if spec is not None and spec.kind == "database":
        return "db_issue", f"{root} {_symptom(signals)}"

    any_errors = any(a.signal == "error_rate" for a in anomalies)
    surging = sorted(
        {
            a.service
            for a in anomalies
            if a.signal == "rps"
            and a.detector == "ewma"
            and (s := catalog.get(a.service)) is not None
            and s.user_facing
        }
    )
    if surging and not any_errors:
        return "traffic_surge", f"{surging[0]} traffic surge"

    symptom = _symptom(signals)
    if others and (errors or LATENCY_SIGNALS & signals):
        return "dependency_failure", f"{root} {symptom} affecting {', '.join(others)}"
    if others:
        return "unknown", f"{root} {symptom} affecting {', '.join(others)}"
    return "unknown", f"{root} {symptom}"


def assess(
    anomalies: Sequence[AnomalyRef],
    graph: CallGraph,
    catalog: Catalog,
    changes: Sequence[ChangeEvent],
    *,
    now: datetime,
    deploy_window_s: float = 600.0,
) -> IncidentAssessment:
    """Assess one incident from its anomalies (open and closed) and recent changes."""
    if not anomalies:
        raise ValueError("assess() needs at least one anomaly")

    first: dict[str, datetime] = {}
    for a in anomalies:
        if a.service not in first or a.started_at < first[a.service]:
            first[a.service] = a.started_at
    candidates = _rank(first, graph, changes, now, deploy_window_s)
    root = candidates[0].service
    rest = sorted(s for s in first if s != root)
    by_first = sorted(rest, key=lambda s: (first[s], s))

    severity = _severity(anomalies, catalog)
    category, title = _classify(root, anomalies, by_first, catalog, changes, now, deploy_window_s)

    root_spec = catalog.get(root)
    crit = (
        CRITICALITY_WEIGHT[root_spec.criticality]
        if root_spec is not None
        else UNKNOWN_CRITICALITY_WEIGHT
    )
    app = {s.name for s in catalog.app_services()}
    others = app - {root}
    blast = min(1.0, len(graph.callers_of(root) & others) / max(1, len(others)))
    user_facing = any((spec := catalog.get(s)) is not None and spec.user_facing for s in first)
    points = {
        "severity": P_SEVERITY * SEVERITY_WEIGHT[severity],
        "criticality": P_CRITICALITY * crit,
        "blast_radius": P_BLAST * blast,
        "user_facing": P_USER_FACING * (1.0 if user_facing else 0.0),
    }

    return IncidentAssessment(
        title=_cap(title),
        severity=severity,
        category=category,
        root_service=root,
        root_candidates=candidates,
        affected_services=(root, *rest),
        priority_score=round(sum(points.values()), 1),
        priority_breakdown={k: round(v, 1) for k, v in points.items()},
    )
