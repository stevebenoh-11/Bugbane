"""Deterministic RCA when the LLM is unavailable or fails (BUILD_PLAN 8.5 "Fallback", D-003).

Category rules, first match wins:
  1. OOM event / OOM-killed container on a service      -> resource_exhaustion (there)
  2. predictive memory anomaly                          -> resource_exhaustion (there)
  3. deploy <= 30 min ago on an anomalous service + an
     error-rate / error-budget / log anomaly            -> bad_deployment (the deployed service)
  4. container died (non-zero / unknown exit code)      -> crash (there)
  5. rps surge anomaly + CPU anomaly                    -> traffic_surge (upstream-most surging svc)
  6. DB pool anomaly                                    -> db_issue (there)
  7. >= 2 degraded services, deterministic top
     candidate degraded first or called by the others  -> dependency_failure (top candidate)
  8. otherwise                                          -> the assessment's own root and category
Rules 5-6 run before 7 because a surge or a saturated pool also slows every caller.

Claims are built from stored evidence only (ref, entity, and a number present in that payload), so
they are grounded by construction: grounding = 1.0, the LLM term is dropped (D-003).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final

from sentinel_brain.correlation.model import AnomalyRef, Category
from sentinel_brain.investigation.model import (
    Diagnosis,
    EvidenceItem,
    InvestigationContext,
    ScoredHypothesis,
    VerifiedClaim,
)
from sentinel_brain.investigation.precollect import _ARROW, anomaly_ref
from sentinel_brain.investigation.sanitize import is_suspicious, normalize_line
from sentinel_brain.investigation.scoring import confidence, heuristic_agreement

RECENT_DEPLOY_S: Final = 1800.0
MAX_CLAIMS: Final = 4
CONCLUSIVE_AT: Final = 0.5
MIN_EVIDENCE: Final = 2
EXPLANATION_MAX: Final = 600
SUMMARY_MAX: Final = 800
CLAIM_MAX: Final = 300
_ERROR_SIGNALS: Final = frozenset({"error_rate", "error_budget"})
_DEGRADED_SIGNALS: Final = frozenset({"p95_ms", "error_rate", "error_budget", "health"})
_MEMORY_SIGNALS: Final = frozenset({"mem_mb", "mem_pct"})


@dataclass(frozen=True, slots=True)
class _Verdict:
    root: str
    category: Category
    lead: str
    support: tuple[EvidenceItem, ...]


class _Facts:
    """Indexes over the incident's anomalies, changes and evidence."""

    def __init__(self, ctx: InvestigationContext, evidence: Sequence[EvidenceItem]) -> None:
        self.ctx = ctx
        self.anomalies = sorted(ctx.anomalies, key=lambda a: (a.started_at, a.id))
        self.evidence = [e for e in evidence if not e.quarantined]
        self.by_anomaly: dict[str, EvidenceItem] = {}
        for e in self.evidence:
            aid = e.payload.get("anomaly_id")
            if isinstance(aid, str):
                self.by_anomaly.setdefault(aid, e)
        self.anomalous = list(dict.fromkeys(a.service for a in self.anomalies))
        ranked = sorted(ctx.assessment.root_candidates, key=lambda c: (c.rank, -c.score))
        self.top = ranked[0].service if ranked else ctx.assessment.root_service

    def items(self, *kinds: str, service: str | None = None) -> list[EvidenceItem]:
        return [
            e
            for e in self.evidence
            if (not kinds or e.kind in kinds) and (service is None or e.service == service)
        ]

    def for_anomaly(self, a: AnomalyRef) -> list[EvidenceItem]:
        item = self.by_anomaly.get(anomaly_ref(a.id))
        return [item] if item else []

    def metric(self, service: str, signal: str) -> list[EvidenceItem]:
        return [
            e
            for e in self.items("metric", service=service)
            if e.payload.get("signal") == signal and "anomaly_id" not in e.payload
        ]

    def callers(self, service: str) -> set[str]:
        out: set[str] = set()
        for g in self.items("graph"):
            callers = g.payload.get("callers")
            if isinstance(callers, dict) and isinstance(callers.get(service), list):
                out.update(str(s) for s in callers[service])
            for edge in g.payload.get("edges") or []:
                if isinstance(edge, dict) and edge.get("target") == service:
                    out.add(str(edge.get("source")))
        return out


def _is_error_anomaly(a: AnomalyRef) -> bool:
    return a.signal in _ERROR_SIGNALS or a.detector == "log" or a.signal.startswith("log:")


def _is_degraded(a: AnomalyRef) -> bool:
    return a.signal in _DEGRADED_SIGNALS or _is_error_anomaly(a)


def _values(item: EvidenceItem) -> dict[str, float]:
    raw = item.payload.get("values")
    out: dict[str, float] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v):
                out[str(k)] = float(v)
    for k, v in item.payload.items():
        if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v):
            out.setdefault(str(k), float(v))
    return out


def _events_with(item: EvidenceItem, action: str) -> list[dict[str, Any]]:
    rows = item.payload.get("events")
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict) and str(r.get("action", "")).startswith(action)]


def _containers(item: EvidenceItem) -> list[dict[str, Any]]:
    rows = item.payload.get("containers")
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _dedupe(items: Iterable[EvidenceItem]) -> tuple[EvidenceItem, ...]:
    seen: dict[int, EvidenceItem] = {}
    for e in items:
        seen.setdefault(e.id, e)
    return tuple(seen.values())


# ---------- rules ----------
def _oom(f: _Facts) -> _Verdict | None:
    for service in [*f.anomalous, *f.ctx.assessment.affected_services]:
        items = [
            e
            for e in f.items("event", service=service)
            if _events_with(e, "oom")
            or any(c.get("oom_killed") for c in _containers(e))
            or str(e.payload.get("change")) == "oom"
            or "oom-killed" in e.summary.lower()
        ]
        changed = any(c.kind == "oom" and c.service == service for c in f.ctx.changes)
        if items or changed:
            support = [*items, *f.metric(service, "mem_mb"), *f.metric(service, "mem_pct")]
            return _Verdict(
                service,
                "resource_exhaustion",
                f"{service} was OOM-killed: its memory reached the container limit.",
                _dedupe(support),
            )
    return None


def _predictive_memory(f: _Facts) -> _Verdict | None:
    for a in f.anomalies:
        if a.detector == "predictive" and a.signal in _MEMORY_SIGNALS:
            support = [*f.for_anomaly(a), *f.metric(a.service, a.signal)]
            return _Verdict(
                a.service,
                "resource_exhaustion",
                f"{a.service} memory is rising steadily and is predicted to reach its limit"
                " (memory leak).",
                _dedupe(support),
            )
    return None


def same_version(detail: str) -> bool:
    """A redeploy of the version already running ("v1 → v1"): it introduces no new code."""
    parts = [p.strip() for p in _ARROW.split(detail) if p.strip()]
    return len(parts) >= 2 and parts[0] == parts[-1]


def _bad_deployment(f: _Facts) -> _Verdict | None:
    cutoff = f.ctx.now - timedelta(seconds=RECENT_DEPLOY_S)
    deployed = [
        c
        for c in sorted(f.ctx.changes, key=lambda c: c.ts, reverse=True)
        if c.kind in {"deploy", "version_change"}
        and c.ts >= cutoff
        and c.service in f.anomalous
        and not same_version(c.detail)
    ]
    errors = [a for a in f.anomalies if _is_error_anomaly(a)]
    if not deployed or not errors:
        return None
    own = [c for c in deployed if any(a.service == c.service for a in errors)]
    change = (own or deployed)[0]
    service = change.service
    related = [a for a in errors if a.service == service] or errors
    support = [
        *f.items("deploy", service=service),
        *(e for a in related for e in f.for_anomaly(a)),
        *f.items("log", service=service),
        *f.metric(service, "error_rate"),
    ]
    detail = normalize_line(change.detail, max_chars=60)
    return _Verdict(
        service,
        "bad_deployment",
        f"{service} was deployed ({detail}) shortly before its errors started; the new version"
        " is the likely cause.",
        _dedupe(support),
    )


def _crash(f: _Facts) -> _Verdict | None:
    for service in [*f.anomalous, *f.ctx.assessment.affected_services]:
        items = [
            e
            for e in f.items("event", service=service)
            if any(r.get("exit_code") != 0 for r in _events_with(e, "die"))
            or any(not c.get("running", True) for c in _containers(e))
            or (e.payload.get("change") == "die" and "exit 0" not in str(e.payload.get("detail")))
        ]
        changed = any(
            c.kind == "die" and c.service == service and c.detail != "exit 0" for c in f.ctx.changes
        )
        # A clean stop (exit code 0: compose recreate, operator stop) is not a crash.
        container_anomaly = [
            a
            for a in f.anomalies
            if a.service == service
            and a.signal == "container"
            and not any("exit code 0" in e.summary for e in f.for_anomaly(a))
        ]
        if items or changed or container_anomaly:
            support = [*items, *(e for a in container_anomaly for e in f.for_anomaly(a))]
            return _Verdict(
                service,
                "crash",
                f"{service} container died unexpectedly and the service went down.",
                _dedupe(support),
            )
    return None


def _traffic_surge(f: _Facts) -> _Verdict | None:
    rps = [a for a in f.anomalies if a.signal == "rps"]
    cpu = [a for a in f.anomalies if a.signal == "cpu_pct"]
    if not rps or not cpu:
        return None
    surging = list(dict.fromkeys(a.service for a in rps))
    upstream = [s for s in surging if not (f.callers(s) & set(surging))] or surging
    service = upstream[0]
    support = [
        *(e for a in rps if a.service == service for e in f.for_anomaly(a)),
        *(e for a in cpu for e in f.for_anomaly(a)),
        *f.metric(service, "rps"),
    ]
    return _Verdict(
        service,
        "traffic_surge",
        f"{service} received a traffic surge that pushed CPU and latency up.",
        _dedupe(support),
    )


def _db_issue(f: _Facts) -> _Verdict | None:
    pool = [a for a in f.anomalies if a.signal == "db_pool_in_use"]
    if not pool:
        return None
    service = pool[0].service
    support = [*(e for a in pool for e in f.for_anomaly(a)), *f.metric(service, "db_pool_in_use")]
    return _Verdict(
        service,
        "db_issue",
        f"{service} exhausted its database connection pool.",
        _dedupe(support),
    )


def _dependency(f: _Facts) -> _Verdict | None:
    degraded = [a for a in f.anomalies if _is_degraded(a)]
    services = list(dict.fromkeys(a.service for a in degraded))
    if len(services) < 2:
        return None
    root = f.top if f.top in services else services[0]
    others = set(services) - {root}
    if services[0] != root and not (f.callers(root) & others):
        return None
    upstream = sorted(others)
    support = [
        *(e for a in degraded if a.service == root for e in f.for_anomaly(a)),
        *(e for a in degraded if a.service == root for e in f.metric(root, a.signal)),
        *f.items("graph"),
        *(e for a in degraded if a.service != root for e in f.for_anomaly(a)),
    ]
    return _Verdict(
        root,
        "dependency_failure",
        f"{root} degraded first and its callers ({', '.join(upstream)}) degraded after it:"
        f" the failure propagates from {root}.",
        _dedupe(support),
    )


def _assessment(f: _Facts) -> _Verdict:
    a = f.ctx.assessment
    root = a.root_service or f.top or (f.anomalous[0] if f.anomalous else "unknown")
    support = [
        *(e for an in f.anomalies if an.service == root for e in f.for_anomaly(an)),
        *(e for e in f.evidence if e.service == root and e.kind != "runbook"),
    ]
    return _Verdict(
        root,
        a.category,
        f"The deterministic assessment points at {root} ({a.category.replace('_', ' ')}).",
        _dedupe(support),
    )


_RULES = (_oom, _predictive_memory, _bad_deployment, _crash, _traffic_surge, _db_issue, _dependency)


# ---------- hypothesis building ----------
def _claim(item: EvidenceItem, root: str) -> VerifiedClaim | None:
    if is_suspicious(item.summary):
        return None
    values = _values(item)
    signal = item.payload.get("signal")
    prefer = [str(signal)] if isinstance(signal, str) else []
    prefer += ["slope_mb_s", "slope_per_s", "max", "exit_code", "lines", "minutes_before_anomaly"]
    value = next((values[k] for k in prefer if k in values), None)
    if value is None and values:
        value = next(iter(values.values()))
    return VerifiedClaim(
        text=normalize_line(item.summary, max_chars=CLAIM_MAX),
        evidence_id=item.ref,
        entity=item.service or root,
        value=value,
        verified=True,
    )


def _hypothesis(rank: int, v: _Verdict, f: _Facts) -> ScoredHypothesis:
    support = list(v.support)
    if len(support) < MIN_EVIDENCE:
        extra = [e for e in f.evidence if e.service == v.root and e.kind != "runbook"]
        support = list(_dedupe([*support, *extra]))
    claims = [c for c in (_claim(e, v.root) for e in support[:MAX_CLAIMS]) if c is not None]
    refs = tuple(dict.fromkeys(e.ref for e in support))
    grounding = 1.0 if claims else 0.0
    heuristic = heuristic_agreement(v.root, f.ctx.assessment.root_candidates)
    final = confidence(None, grounding, heuristic, None)
    texts = " ".join(c.text for c in claims[:2])
    explanation = f"{v.lead} {texts}".strip()
    if len(explanation) > EXPLANATION_MAX:
        explanation = explanation[: EXPLANATION_MAX - 1].rstrip() + "…"
    return ScoredHypothesis(
        rank=rank,
        root_service=v.root,
        category=v.category,
        explanation=explanation,
        evidence_ids=refs,
        claims=tuple(claims),
        llm_confidence=None,
        grounding_score=grounding,
        heuristic_agreement=heuristic,
        kb_match=None,
        final_confidence=round(final, 4),
        status="accepted" if len(refs) >= MIN_EVIDENCE else "ungrounded",
    )


def fallback_diagnosis(
    ctx: InvestigationContext, evidence: Sequence[EvidenceItem], *, reason: str
) -> Diagnosis:
    f = _Facts(ctx, evidence)
    verdict = next((v for rule in _RULES if (v := rule(f)) is not None), None) or _assessment(f)
    hypotheses = [_hypothesis(1, verdict, f)]
    a = ctx.assessment
    alt_root = a.root_service or f.top
    if alt_root and (alt_root, a.category) != (verdict.root, verdict.category):
        hypotheses.append(_hypothesis(2, _assessment(f), f))
    top = hypotheses[0]
    missing = [f"LLM analysis unavailable ({reason}); diagnosis uses deterministic rules only."]
    if top.status == "ungrounded":
        missing.append(f"fewer than {MIN_EVIDENCE} evidence items support {top.root_service}.")
    summary = (
        f"Deterministic RCA (degraded mode): {top.root_service} {top.category}"
        f" (confidence {top.final_confidence:.2f}). {verdict.lead}"
    )[:SUMMARY_MAX]
    return Diagnosis(
        rca_status="CONCLUSIVE" if top.final_confidence >= CONCLUSIVE_AT else "INCONCLUSIVE",
        summary=summary,
        hypotheses=tuple(hypotheses),
        missing_information=tuple(missing),
        degraded_mode=True,
        degraded_reason=reason,
    )
