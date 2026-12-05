"""Deterministic evidence pre-collection (BUILD_PLAN 8.4).

Runs before the LLM so an incident always has evidence, even when the Investigator or the Diagnoser
fails: anomaly explanations, metric windows, error logs, Docker events, recent changes, the
dependency subgraph and the runbook for the assessed category. KB matches arrive in Phase 6.

The draft builders here are shared with the Investigator's read-only tools (`tools.py`).
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final

from sentinel_brain.catalog import Catalog
from sentinel_brain.collectors.model import SIGNALS, DockerEvent, LogTemplateHit, Signal
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.correlation.callgraph import CallGraph
from sentinel_brain.correlation.changes import ChangeTracker
from sentinel_brain.correlation.model import AnomalyRef, Category, ChangeEvent
from sentinel_brain.detection.model import DetectorName
from sentinel_brain.investigation.model import (
    EvidenceDraft,
    EvidenceKind,
    Inventory,
    InvestigationContext,
)
from sentinel_brain.investigation.sanitize import (
    REASONS_KEY,
    harden_draft,
    matched_rules,
    normalize_line,
    sanitize_lines,
    sanitize_text,
)
from sentinel_brain.settings import CONFIG_DIR

RUNBOOKS_DIR: Final = CONFIG_DIR / "runbooks"
METRIC_WINDOW_S: Final = 300.0
EVENT_WINDOW_S: Final = 300.0
CHANGE_WINDOW_S: Final = 1800.0
MAX_LOG_LINES: Final = 50
MAX_RUNBOOK_CHARS: Final = 4000
ERROR_LEVELS: Final = frozenset({"ERROR", "CRITICAL"})
LEVELS: Final[tuple[str, ...]] = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
EVENT_ACTIONS: Final = ("die", "oom", "restart", "kill", "start", "stop", "health_status")
DEPLOY_KINDS: Final = frozenset({"deploy", "version_change"})

_DETECTOR_KIND: Final[dict[DetectorName, EvidenceKind]] = {
    "ewma": "metric",
    "isolation_forest": "metric",
    "slo": "metric",
    "burn_rate": "metric",
    "predictive": "metric",
    "event": "event",
    "log": "log",
}
# Non-collector anomaly signals -> the metric worth a window for them.
_SIGNAL_METRIC: Final[dict[str, Signal]] = {"error_budget": "error_rate", "container": "restarts"}
_EXPLANATION_NUMBERS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("slope_mb_s", re.compile(r"rising (-?\d+(?:\.\d+)?) MB/s")),
    ("limit_mb", re.compile(r"limit (\d+(?:\.\d+)?) MB")),
    ("z", re.compile(r"\(z=(-?\d+(?:\.\d+)?)")),
    ("ratio", re.compile(r"(\d+(?:\.\d+)?)x\b")),
    ("exit_code", re.compile(r"exit code (-?\d+)")),
    ("count", re.compile(r"\((\d+) lines? so far\)")),
)
_ETA: Final = re.compile(r"~(?:(\d+)m)?(\d+)s")
_ARROW: Final = re.compile(r"\s*(?:→|->)\s*")


# ---------- small helpers ----------
def anomaly_ref(anomaly_id: int) -> str:
    return f"AN-{anomaly_id:04d}"


def _r(x: float, nd: int = 4) -> float:
    return round(x, nd) if math.isfinite(x) else 0.0


def _ts(dt: datetime) -> str:
    return dt.isoformat()


def _as_signal(signal: str) -> Signal | None:
    if signal in SIGNALS:
        return signal
    return _SIGNAL_METRIC.get(signal)


def _slope(points: Sequence[tuple[datetime, float]]) -> float:
    """Least-squares slope in units per second (0 with < 2 points)."""
    if len(points) < 2:
        return 0.0
    t0 = points[0][0]
    xs = [(t - t0).total_seconds() for t, _ in points]
    ys = [v for _, v in points]
    mx, my = math.fsum(xs) / len(xs), math.fsum(ys) / len(ys)
    den = math.fsum((x - mx) ** 2 for x in xs)
    if den == 0:
        return 0.0
    return math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / den


def _num(x: float) -> str:
    return f"{x:.0f}" if abs(x) >= 100 else f"{x:.3g}"


def _versions_of(change: ChangeEvent) -> tuple[str | None, str | None]:
    """(from, to) versions from a deploy/version_change/start detail."""
    detail = change.detail.strip()
    if change.kind == "start":
        rest = detail.removeprefix("started").strip()
        return None, rest or None
    parts = [p for p in _ARROW.split(detail) if p]
    if len(parts) >= 2:
        return parts[0], parts[-1]
    return None, parts[0] if parts else None


def version_entities(service: str, *versions: str | None) -> list[str]:
    out = [service]
    for v in versions:
        if v:
            out.extend((v, f"{service}:{v}"))
    return list(dict.fromkeys(out))


# ---------- builders (also used by tools.py) ----------
def anomaly_draft(
    anomaly: AnomalyRef,
    explanation: str | None,
    store: TelemetryStore,
    catalog: Catalog,
) -> EvidenceDraft:
    kind = _DETECTOR_KIND.get(anomaly.detector, "metric")
    values: dict[str, float] = {"score": _r(anomaly.score)}
    signal = _as_signal(anomaly.signal)
    if signal is not None and anomaly.signal in SIGNALS:
        series = [(t, v) for t, v in store.series(anomaly.service, signal) if v is not None]
        before = [v for t, v in series if t < anomaly.started_at]
        after = [v for t, v in series if t >= anomaly.started_at]
        if after:
            values[signal] = _r(after[-1])
            values["peak"] = _r(max(after))
        if len(before) >= 2:
            values["baseline_mean"] = _r(math.fsum(before) / len(before))
        spec = catalog.get(anomaly.service)
        if anomaly.detector == "slo" and spec is not None and spec.slo is not None:
            if signal == "p95_ms":
                values["threshold"] = spec.slo.latency_p95_ms
            elif signal == "error_rate":
                values["threshold"] = spec.slo.error_rate
    text, reason = sanitize_text(explanation or "")
    rules = matched_rules(explanation) if explanation else ()
    if explanation and reason is None:
        for name, pattern in _EXPLANATION_NUMBERS:
            m = pattern.search(explanation)
            if m:
                values[name] = float(m.group(1))
        eta = _ETA.search(explanation)
        if eta:
            values["eta_s"] = float(int(eta.group(1) or 0) * 60 + int(eta.group(2)))
        if "limit_mb" in values:
            values.setdefault("threshold", values["limit_mb"])
    quarantined = reason is not None
    if quarantined or not explanation:
        summary = (
            f"{anomaly.service} {anomaly.signal} anomaly ({anomaly.detector}, {anomaly.severity},"
            f" score {anomaly.score:.2f}) since {anomaly.started_at:%H:%M:%S}"
            + ("; explanation quarantined." if quarantined else ".")
        )
    else:
        summary = text
    payload: dict[str, Any] = {
        "anomaly_id": anomaly_ref(anomaly.id),
        "signal": anomaly.signal,
        "detector": anomaly.detector,
        "anomaly_kind": anomaly.kind,
        "severity": anomaly.severity,
        "started_at": _ts(anomaly.started_at),
        "explanation": text if explanation else None,
        "values": values,
        "entities": [anomaly.service],
    }
    if quarantined:
        payload[REASONS_KEY] = list(rules)
    return EvidenceDraft(
        kind=kind,
        source=f"detector:{anomaly.detector}:{anomaly.signal}{{service={anomaly.service}}}",
        summary=summary,
        payload=payload,
        quarantined=quarantined,
        service=anomaly.service,
    )


def metric_window_draft(
    store: TelemetryStore, service: str, signal: Signal, window_s: float = METRIC_WINDOW_S
) -> EvidenceDraft | None:
    points = [(t, v) for t, v in store.series(service, signal, window_s) if v is not None]
    if not points:
        return None
    vals = [v for _, v in points]
    start, end = vals[0], vals[-1]
    slope = _slope(points)
    values = {
        "start": _r(start),
        "end": _r(end),
        "min": _r(min(vals)),
        "max": _r(max(vals)),
        "mean": _r(math.fsum(vals) / len(vals)),
        "slope_per_s": _r(slope, 6),
        "n": float(len(vals)),
    }
    step = max(1, math.ceil(len(points) / 30))
    sampled = [[t.strftime("%H:%M:%S"), _r(v)] for t, v in points[::step]]
    minutes = window_s / 60
    summary = (
        f"{service} {signal} over the last {minutes:g} min: {_num(start)} -> {_num(end)}"
        f" (min {_num(min(vals))}, max {_num(max(vals))}, mean {_num(values['mean'])},"
        f" slope {slope:+.3g}/s, {len(vals)} samples)."
    )
    return EvidenceDraft(
        kind="metric",
        source=f"prometheus:{signal}{{service={service}}}",
        summary=summary,
        payload={
            "signal": signal,
            "window_s": window_s,
            "from": _ts(points[0][0]),
            "to": _ts(points[-1][0]),
            "values": values,
            "points": sampled,
            "entities": [service],
        },
        service=service,
    )


def logs_draft(
    service: str,
    hits: Sequence[LogTemplateHit],
    *,
    label: str = "ERROR/CRITICAL",
    max_lines: int = MAX_LOG_LINES,
) -> EvidenceDraft | None:
    """Log template hits (oldest first) -> one log draft with templates, counts and examples."""
    hits = list(hits)[-max_lines:]
    if not hits:
        return None
    by_template: dict[int, LogTemplateHit] = {}
    window_hits: Counter[int] = Counter()
    for h in hits:
        by_template[h.template_id] = h  # latest hit per template
        window_hits[h.template_id] += 1
    ranked = sorted(by_template.values(), key=lambda h: (-window_hits[h.template_id], -h.count))
    template_text = sanitize_lines([h.template for h in ranked], max_lines=len(ranked))
    newest = list(reversed(hits))
    examples = sanitize_lines([h.example for h in newest], max_lines=max_lines)
    templates = [
        {
            "template_id": h.template_id,
            "template": text,
            "level": h.level,
            "count": h.count,
            "hits": window_hits[h.template_id],
            "last_seen": _ts(h.ts),
            "is_new": h.is_new,
        }
        for h, text in zip(ranked, template_text.lines, strict=True)
    ]
    lines = [
        f"{h.ts:%H:%M:%S} {normalize_line(h.level, max_chars=10)} {text}"
        for h, text in zip(newest, examples.lines, strict=False)
    ]
    values: dict[str, float] = {"lines": float(len(hits)), "templates": float(len(ranked))}
    for h in ranked:
        values[f"template_{h.template_id}_count"] = float(h.count)
        values[f"template_{h.template_id}_hits"] = float(window_hits[h.template_id])
    quarantined = template_text.quarantined or examples.quarantined
    top = ranked[0]
    summary = (
        f"{service} logged {len(hits)} {label} lines across {len(ranked)} log template(s);"
        f" top template #{top.template_id} ({top.level}) has {top.count} lines in total."
    )
    if quarantined:
        summary = summary[:-1] + "; some lines were quarantined as suspicious."
    return EvidenceDraft(
        kind="log",
        source=f"logs:{service}",
        summary=summary,
        payload={
            "templates": templates,
            "lines": lines,
            REASONS_KEY: sorted(set(template_text.reasons) | set(examples.reasons)),
            "values": values,
            "entities": [service],
        },
        quarantined=quarantined,
        service=service,
    )


def error_logs_draft(
    store: TelemetryStore, service: str, *, since: datetime | None = None
) -> EvidenceDraft | None:
    hits = [
        h
        for h in store.log_hits(limit=10_000, service=service)
        if h.level.upper() in ERROR_LEVELS and (since is None or h.ts >= since)
    ]
    return logs_draft(service, hits)


def _event_row(ev: DockerEvent) -> dict[str, Any]:
    return {
        "ts": _ts(ev.ts),
        "action": normalize_line(ev.action, max_chars=64),
        "container": normalize_line(ev.container, max_chars=128),
        "exit_code": ev.exit_code,
    }


def events_draft(service: str, events: Sequence[DockerEvent]) -> EvidenceDraft | None:
    if not events:
        return None
    actions = Counter(normalize_line(e.action, max_chars=64).split(":")[0] for e in events)
    containers = sorted({normalize_line(e.container, max_chars=128) for e in events})
    values: dict[str, float] = {a: float(n) for a, n in actions.items()}
    codes = [e.exit_code for e in events if e.exit_code is not None]
    if codes:
        values["exit_code"] = float(codes[-1])
    counts = ", ".join(f"{n} {a}" for a, n in sorted(actions.items()))
    code_txt = f" (last exit code {codes[-1]})" if codes else ""
    summary = (
        f"{service} had {counts} container event(s){code_txt} between"
        f" {events[0].ts:%H:%M:%S} and {events[-1].ts:%H:%M:%S} on {', '.join(containers)}."
    )
    return EvidenceDraft(
        kind="event",
        source=f"docker:events{{service={service}}}",
        summary=summary,
        payload={
            "events": [_event_row(e) for e in events],
            "values": values,
            "entities": [service, *containers],
        },
        service=service,
    )


def container_state_draft(store: TelemetryStore, service: str) -> EvidenceDraft | None:
    """Current container states, only when one is abnormal (down, OOM, unhealthy, restarts)."""
    rows = store.containers(service)
    bad = [
        c
        for c in rows
        if not c.running or c.oom_killed or c.health == "unhealthy" or c.restarts > 0
    ]
    if not bad:
        return None
    values: dict[str, float] = {
        "running": float(sum(c.running for c in rows)),
        "containers": float(len(rows)),
        "restarts": float(sum(c.restarts for c in rows)),
        "oom_killed": float(sum(c.oom_killed for c in rows)),
    }
    codes = [c.exit_code for c in bad if c.exit_code is not None]
    if codes:
        values["exit_code"] = float(codes[-1])
    parts = []
    for c in bad:
        state = "running" if c.running else "not running"
        extra = [f"exit code {c.exit_code}"] if c.exit_code is not None else []
        extra += ["OOM-killed"] if c.oom_killed else []
        extra += [f"{c.restarts} restarts"] if c.restarts else []
        extra += ["unhealthy"] if c.health == "unhealthy" else []
        parts.append(f"{normalize_line(c.container, max_chars=128)} {state} ({', '.join(extra)})")
    return EvidenceDraft(
        kind="event",
        source=f"docker:containers{{service={service}}}",
        summary=f"{service} containers: {'; '.join(parts)}.",
        payload={
            "containers": [
                {
                    "container": normalize_line(c.container, max_chars=128),
                    "running": c.running,
                    "health": c.health,
                    "restarts": c.restarts,
                    "exit_code": c.exit_code,
                    "oom_killed": c.oom_killed,
                    "version": c.version,
                }
                for c in rows
            ],
            "values": values,
            "entities": [service, *(normalize_line(c.container, max_chars=128) for c in rows)],
        },
        service=service,
    )


def change_draft(change: ChangeEvent, reference: datetime) -> EvidenceDraft:
    """One change; `reference` is the incident's first anomaly (or now)."""
    before_s = (reference - change.ts).total_seconds()
    when = (
        f"{abs(before_s) / 60:.1f} min {'before' if before_s >= 0 else 'after'} the first anomaly"
    )
    detail = normalize_line(change.detail, max_chars=200)
    values = {
        "seconds_before_anomaly": _r(before_s, 1),
        "minutes_before_anomaly": _r(before_s / 60, 2),
    }
    if change.kind in DEPLOY_KINDS:
        old, new = _versions_of(change)
        entities = version_entities(change.service, old, new)
        summary = f"{change.service} was deployed {new or detail} ({detail}) {when}."
        return EvidenceDraft(
            kind="deploy",
            source=f"changes:{change.kind}{{service={change.service}}}",
            summary=summary,
            payload={
                "change": change.kind,
                "detail": detail,
                "ts": _ts(change.ts),
                "from_version": old,
                "to_version": new,
                "values": values,
                "entities": entities,
            },
            service=change.service,
        )
    _, version = _versions_of(change) if change.kind == "start" else (None, None)
    return EvidenceDraft(
        kind="event",
        source=f"changes:{change.kind}{{service={change.service}}}",
        summary=f"{change.service} container {change.kind} ({detail}) {when}.",
        payload={
            "change": change.kind,
            "detail": detail,
            "ts": _ts(change.ts),
            "values": values,
            "entities": version_entities(change.service, version),
        },
        service=change.service,
    )


def dependency_draft(
    catalog: Catalog, store: TelemetryStore, services: Iterable[str]
) -> EvidenceDraft | None:
    focus = sorted(set(services))
    if not focus:
        return None
    graph = CallGraph.from_catalog(catalog, store)
    declared = set(catalog.declared_edges())
    observed: dict[tuple[str, str], list[tuple[float, float | None]]] = defaultdict(list)
    for e in store.edges():
        observed[(e.source, e.target)].append((e.rps, e.error_rate))
    edges: list[dict[str, Any]] = []
    values: dict[str, float] = {}
    nodes: set[str] = set(focus)
    for source, target in sorted(graph.edges):
        if source not in focus and target not in focus:
            continue
        nodes.update((source, target))
        samples = observed.get((source, target), [])
        rps = math.fsum(r for r, _ in samples if math.isfinite(r)) if samples else None
        errs = [er for _, er in samples if er is not None and math.isfinite(er)]
        err = max(errs) if errs else None
        edges.append(
            {
                "source": source,
                "target": target,
                "declared": (source, target) in declared,
                "discovered": bool(samples),
                "rps": None if rps is None else _r(rps),
                "error_rate": None if err is None else _r(err),
            }
        )
        if rps is not None:
            values[f"{source}->{target}.rps"] = _r(rps)
        if err is not None:
            values[f"{source}->{target}.error_rate"] = _r(err)
    callers = {s: sorted(graph.callers_of(s)) for s in focus}
    callees = {s: sorted(graph.calls(s)) for s in focus}
    desc = "; ".join(
        f"{s} is called by {', '.join(callers[s]) or 'nobody'} and calls"
        f" {', '.join(callees[s]) or 'nothing'}"
        for s in focus
    )
    return EvidenceDraft(
        kind="graph",
        source="callgraph:declared+discovered",
        summary=f"Dependency subgraph ({len(edges)} edges): {desc}.",
        payload={
            "focus": focus,
            "edges": edges,
            "callers": callers,
            "callees": callees,
            "values": values,
            "entities": sorted(nodes),
        },
        service=focus[0] if len(focus) == 1 else None,
    )


def runbook_path(category: str, runbooks_dir: Path = RUNBOOKS_DIR) -> Path | None:
    for name in (f"{category}.md", f"{category.replace('_', '-')}.md"):
        path = runbooks_dir / name
        if path.is_file():
            return path
    return None


def runbook_draft(category: str, runbooks_dir: Path = RUNBOOKS_DIR) -> EvidenceDraft | None:
    path = runbook_path(category, runbooks_dir)
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    text = text.strip()[:MAX_RUNBOOK_CHARS]
    if not text:
        return None
    return EvidenceDraft(
        kind="runbook",
        source=f"runbook:{path.name}",
        summary=f"Runbook for {category} ({path.name}, {len(text.splitlines())} lines).",
        payload={"category": category, "text": text, "values": {}, "entities": []},
    )


# ---------- pre-collection ----------
def _anomalous_signals(anomalies: Sequence[AnomalyRef]) -> dict[str, list[Signal]]:
    out: dict[str, list[Signal]] = defaultdict(list)
    for a in sorted(anomalies, key=lambda a: a.started_at):
        signal = _as_signal(a.signal)
        if signal is not None and signal not in out[a.service]:
            out[a.service].append(signal)
        out.setdefault(a.service, [])
    return dict(out)


def precollect(
    ctx: InvestigationContext,
    store: TelemetryStore,
    catalog: Catalog,
    *,
    runbooks_dir: Path = RUNBOOKS_DIR,
) -> list[EvidenceDraft]:
    """Evidence that exists before (and without) any LLM call. Order: anomalies, metric windows,
    error logs, Docker events/containers, changes, dependency subgraph, runbook."""
    anomalies = sorted(ctx.anomalies, key=lambda a: (a.started_at, a.id))
    first = anomalies[0].started_at if anomalies else ctx.now
    signals = _anomalous_signals(anomalies)
    anomalous = list(signals)
    affected = list(dict.fromkeys([*anomalous, *ctx.assessment.affected_services]))
    drafts: list[EvidenceDraft] = []

    # (a) anomaly explanations
    drafts.extend(
        anomaly_draft(a, ctx.anomaly_explanations.get(a.id), store, catalog) for a in anomalies
    )
    # (b) metric windows
    for service in anomalous:
        for signal in signals[service]:
            d = metric_window_draft(store, service, signal)
            if d is not None:
                drafts.append(d)
    # (c) error logs
    for service in anomalous:
        d = error_logs_draft(store, service)
        if d is not None:
            drafts.append(d)
    # (d) Docker events ±5 min around the first anomaly, and abnormal container states
    lo, hi = first - timedelta(seconds=EVENT_WINDOW_S), first + timedelta(seconds=EVENT_WINDOW_S)
    for service in affected:
        evs = [
            e
            for e in store.events(limit=10_000, service=service)
            if lo <= e.ts <= hi and e.action.startswith(EVENT_ACTIONS)
        ]
        for d in (events_draft(service, evs), container_state_draft(store, service)):
            if d is not None:
                drafts.append(d)
    # (e) changes ±30 min
    window = timedelta(seconds=CHANGE_WINDOW_S)
    drafts.extend(
        change_draft(c, first)
        for c in sorted(ctx.changes, key=lambda c: c.ts)
        if abs(c.ts - first) <= window
    )
    # (f) dependency subgraph
    graph = dependency_draft(catalog, store, affected)
    if graph is not None:
        drafts.append(graph)
    # (g) runbook for the assessed category
    rb = runbook_draft(ctx.assessment.category, runbooks_dir)
    if rb is not None:
        drafts.append(rb)
    # (h) security sweep (Phase 8): instruction-like log lines near the incident
    drafts.extend(security_sweep(store, catalog, affected, set(anomalous), lo))
    return [harden_draft(d) for d in drafts]


def neighbourhood(catalog: Catalog, store: TelemetryStore, services: Iterable[str]) -> list[str]:
    """`services` plus their direct callers and callees (declared or observed)."""
    graph = CallGraph.from_catalog(catalog, store)
    out = list(dict.fromkeys(services))
    for s in list(out):
        out.extend(sorted(graph.callers_of(s) | graph.calls(s)))
    return list(dict.fromkeys(out))


def security_sweep(
    store: TelemetryStore,
    catalog: Catalog,
    affected: Sequence[str],
    error_logs_from: set[str],
    since: datetime,
) -> list[EvidenceDraft]:
    """Instruction-like log lines (any level) logged since `since` by the incident's services and
    their direct neighbours, as quarantined log evidence. Forged lines are not health signals (the
    log detector ignores them, D-061), so without this sweep an injection planted next to a real
    fault would never be seen: it is shown in the Security panel and forces approval (8.6).
    Services in `error_logs_from` already have their ERROR/CRITICAL lines in an error-log draft."""
    drafts: list[EvidenceDraft] = []
    for service in neighbourhood(catalog, store, affected):
        hits = [
            h
            for h in store.instruction_hits(service)
            if h.ts >= since
            and not (service in error_logs_from and h.level.upper() in ERROR_LEVELS)
            and (matched_rules(h.example) or matched_rules(h.template))
        ]
        draft = logs_draft(service, hits, label="instruction-like")
        if draft is None:
            continue
        drafts.append(
            EvidenceDraft(
                kind="log",
                source=f"logs:security-sweep{{service={service}}}",
                summary=(
                    f"{service} logged {len(hits[-MAX_LOG_LINES:])} instruction-like line(s) near"
                    " the incident; all quarantined (withheld from the model, security flag set)."
                ),
                payload=draft.payload,
                quarantined=True,
                service=service,
            )
        )
    return drafts


def build_inventory(
    catalog: Catalog,
    store: TelemetryStore,
    changes: Iterable[ChangeEvent] = (),
    tracker: ChangeTracker | None = None,
) -> Inventory:
    """Services (catalog + observed), container names and known versions (bare and qualified)."""
    services = set(catalog.names()) | set(store.services())
    containers: set[str] = set()
    versions: set[str] = set()
    for c in store.containers():
        containers.add(c.container)
        if c.version:
            versions.update((c.version, f"{c.service}:{c.version}"))
    for change in changes:
        if change.kind in DEPLOY_KINDS or change.kind == "start":
            versions.update(version_entities(change.service, *_versions_of(change))[1:])
    if tracker is not None:
        for name in services:
            v = tracker.version(name)
            if v:
                versions.update((v, f"{name}:{v}"))
    return Inventory(
        services=frozenset(services),
        containers=frozenset(containers),
        versions=frozenset(versions),
    )


def category_runbook(category: Category, runbooks_dir: Path = RUNBOOKS_DIR) -> str | None:
    d = runbook_draft(category, runbooks_dir)
    return None if d is None else str(d.payload["text"])
