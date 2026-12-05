"""Incident fingerprints and similarity (BUILD_PLAN 8.8). Pure and deterministic.

Fingerprint = {root_service, category, sorted anomalous signals, top <= 3 log template ids,
had_recent_deploy}. Similarity is a weighted sum of per-field agreements, where the two set
fields use Jaccard:

    0.30 * [root_service equal]
  + 0.30 * [category equal]
  + 0.25 * jaccard(signals)
  + 0.10 * jaccard(log_templates)
  + 0.05 * [had_recent_deploy equal]

Jaccard of two empty sets is 1.0 (both incidents agree that there is nothing there). Identical
fingerprints score 1.0. With `MATCH_THRESHOLD = 0.75`:
- a different root service or a different category caps the score at 0.70: never a match;
- same service and category matches unless the rest disagrees too much, e.g. disjoint signals but
  same (or no) templates and the same deploy flag score exactly 0.75 (a match: same failure mode
  on the same service), disjoint signals and disjoint templates score 0.65 (no match).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from typing import Any, Final

from sentinel_brain.db.incident_repo import IncidentDetail
from sentinel_brain.kb.model import Fingerprint

W_ROOT_SERVICE: Final = 0.30
W_CATEGORY: Final = 0.30
W_SIGNALS: Final = 0.25
W_TEMPLATES: Final = 0.10
W_DEPLOY: Final = 0.05
WEIGHTS: Final[Mapping[str, float]] = {
    "root_service": W_ROOT_SERVICE,
    "category": W_CATEGORY,
    "signals": W_SIGNALS,
    "log_templates": W_TEMPLATES,
    "had_recent_deploy": W_DEPLOY,
}
MAX_TEMPLATES: Final = 3
UNKNOWN: Final = "unknown"
DEPLOY_CHANGES: Final = frozenset({"deploy", "version_change"})
_LOG_SIGNAL: Final = re.compile(r"^log(?::.*)?$")
_TEMPLATE: Final = re.compile(r"^(?:T|log:)?(\d+)$", re.IGNORECASE)
_LOG_SOURCE: Final = re.compile(r"^logs:(.+)$")


def normalize_signal(signal: str) -> str:
    """`log:9` -> `log` (the template id goes to `log_templates`); other signals unchanged."""
    s = signal.strip()
    return "log" if _LOG_SIGNAL.match(s) else s


def template_ref(template: str | int) -> str | None:
    """`9`, `"9"`, `"T9"` or `"log:9"` -> `"T9"`; anything else -> None."""
    if isinstance(template, bool):
        return None
    if isinstance(template, int):
        return f"T{template}" if template >= 0 else None
    m = _TEMPLATE.fullmatch(template.strip())
    return f"T{int(m.group(1))}" if m else None


def build_fingerprint(
    root_service: str | None,
    category: str | None,
    signals: Iterable[str],
    templates: Iterable[str | int],
    had_recent_deploy: bool,
) -> Fingerprint:
    """Normalized fingerprint: log signals collapsed to `log`, the first 3 distinct templates
    (in the given priority order) as `T<id>`, missing service/category -> `unknown`."""
    refs: list[str] = []
    for t in templates:
        ref = template_ref(t)
        if ref is not None and ref not in refs:
            refs.append(ref)
        if len(refs) == MAX_TEMPLATES:
            break
    return Fingerprint(
        root_service=(root_service or "").strip() or UNKNOWN,
        category=(category or "").strip() or UNKNOWN,
        signals=frozenset(n for s in signals if (n := normalize_signal(s))),
        log_templates=frozenset(refs),
        had_recent_deploy=had_recent_deploy,
    )


def fingerprint_from_json(data: Mapping[str, Any]) -> Fingerprint:
    """Inverse of `Fingerprint.as_json` (tolerant: unknown keys ignored, bad values dropped)."""
    signals = data.get("signals")
    templates = data.get("log_templates")
    return build_fingerprint(
        str(data.get("root_service") or ""),
        str(data.get("category") or ""),
        [s for s in signals if isinstance(s, str)] if isinstance(signals, list) else [],
        [t for t in templates if isinstance(t, str | int)] if isinstance(templates, list) else [],
        bool(data.get("had_recent_deploy", False)),
    )


def _top_hypothesis(detail: IncidentDetail) -> Mapping[str, Any] | None:
    for h in detail.hypotheses:
        if h.get("status") == "accepted":
            return h
    return None


def _log_evidence_service(ev: Mapping[str, Any]) -> str | None:
    m = _LOG_SOURCE.fullmatch(str(ev.get("source") or ""))
    return m.group(1) if m else None


def _evidence_templates(detail: IncidentDetail, root_service: str) -> list[int | str]:
    """Template ids of the log evidence, the root service's evidence first, each in its rank."""
    logs = [e for e in detail.evidence if e.get("kind") == "log"]
    logs.sort(key=lambda e: _log_evidence_service(e) != root_service)  # stable
    out: list[int | str] = []
    for ev in logs:
        payload = ev.get("payload")
        templates = payload.get("templates") if isinstance(payload, Mapping) else None
        if not isinstance(templates, list):
            continue
        for t in templates:
            tid = t.get("template_id") if isinstance(t, Mapping) else None
            if isinstance(tid, int | str):
                out.append(tid)
    return out


def _concerns(ev: Mapping[str, Any], service: str) -> bool:
    """Whether evidence is about `service` (its own field, payload, or summary subject)."""
    if ev.get("service") == service:
        return True
    payload = ev.get("payload")
    if isinstance(payload, Mapping) and payload.get("service") == service:
        return True
    return str(ev.get("summary") or "").startswith(f"{service} ")


def _had_recent_deploy(detail: IncidentDetail, category: str, root: str) -> bool:
    """A deploy of the root service itself (another service's deploy is not this one's)."""
    if category == "bad_deployment":
        return True
    for ev in detail.evidence:
        payload = ev.get("payload")
        deploy = ev.get("kind") == "deploy" or (
            isinstance(payload, Mapping) and payload.get("change") in DEPLOY_CHANGES
        )
        if deploy and _concerns(ev, root):
            return True
    return False


def fingerprint_from_detail(detail: IncidentDetail) -> Fingerprint:
    """Fingerprint of a (diagnosed) incident.

    - root_service/category: the best accepted hypothesis, else the incident's own fields;
    - signals: the linked anomalies' signals (`log:<id>` -> `log`);
    - log_templates: template ids of log anomalies (oldest first), then of log evidence (root
      service first, in the evidence's own ranking); at most 3;
    - had_recent_deploy: deploy / version_change evidence about the root service, or category
      `bad_deployment`.
    """
    top = _top_hypothesis(detail)
    root = str(top.get("root_service") or "") if top else ""
    category = str(top.get("category") or "") if top else ""
    root = root or detail.root_service or UNKNOWN
    category = category or detail.category or UNKNOWN
    anomaly_templates: list[int | str] = [
        a.signal for a in detail.anomalies if a.signal.strip().startswith("log:")
    ]
    return build_fingerprint(
        root,
        category,
        [a.signal for a in detail.anomalies],
        [*anomaly_templates, *_evidence_templates(detail, root)],
        _had_recent_deploy(detail, category, root),
    )


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    """|a & b| / |a | b|; 1.0 when both are empty."""
    union = a | b
    return len(a & b) / len(union) if union else 1.0


def similarity(a: Fingerprint, b: Fingerprint) -> float:
    """Weighted similarity in [0, 1] (weights in the module docstring); symmetric, rounded to 6
    decimals so identical fingerprints give exactly 1.0."""
    parts = (
        W_ROOT_SERVICE * float(a.root_service == b.root_service),
        W_CATEGORY * float(a.category == b.category),
        W_SIGNALS * jaccard(a.signals, b.signals),
        W_TEMPLATES * jaccard(a.log_templates, b.log_templates),
        W_DEPLOY * float(a.had_recent_deploy == b.had_recent_deploy),
    )
    return round(min(1.0, max(0.0, math.fsum(parts))), 6)


__all__ = [
    "MAX_TEMPLATES",
    "WEIGHTS",
    "build_fingerprint",
    "fingerprint_from_detail",
    "fingerprint_from_json",
    "jaccard",
    "normalize_signal",
    "similarity",
    "template_ref",
]
