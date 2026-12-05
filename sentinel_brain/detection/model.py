"""Detection contract: what detectors emit and how an anomaly's lifecycle is reported.

Detectors are pure and synchronous. The DetectionEngine turns per-tick detector hits into lifecycle
updates (opened / updated / closed) keyed by (service, signal, detector); the Monitor agent persists
those and hands them to correlation.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal

Severity = Literal["info", "warning", "critical"]
SEVERITY_RANK: Final[dict[Severity, int]] = {"info": 0, "warning": 1, "critical": 2}

DetectorName = Literal["ewma", "isolation_forest", "slo", "burn_rate", "log", "predictive", "event"]
AnomalyKind = Literal["observed", "predicted"]
UpdateKind = Literal["opened", "updated", "closed"]

# Only anomalies at or above this severity may OPEN an incident; lower ones are recorded and may
# attach to an incident that already exists (BUILD_PLAN 8.2 "meaningful alerts").
INCIDENT_MIN_SEVERITY: Final[Severity] = "warning"


@dataclass(frozen=True, slots=True)
class AnomalyCandidate:
    """One detector's verdict for one (service, signal) at one tick."""

    service: str
    # A collectors Signal ("p95_ms", "mem_mb", ...), or "health", "container" (Docker events),
    # "error_budget" (burn rate), "log:<template_id>" (log detector).
    signal: str
    detector: DetectorName
    kind: AnomalyKind
    ts: datetime
    value: float
    severity: Severity
    score: float  # 0..1 strength, comparable across detectors
    explanation: str  # one human sentence with the numbers, reused as evidence (8.2)
    baseline_mean: float | None = None
    baseline_std: float | None = None
    threshold: float | None = None
    eta_s: float | None = None  # predicted only
    details: Mapping[str, Any] = field(default_factory=dict)  # JSON-safe extras

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.service, self.signal, self.detector)


@dataclass(frozen=True, slots=True)
class AnomalyUpdate:
    kind: UpdateKind
    candidate: AnomalyCandidate  # latest values (for `closed`: the last abnormal candidate)
    started_at: datetime
    ended_at: datetime | None = None


def opens_incident(severity: Severity) -> bool:
    return SEVERITY_RANK[severity] >= SEVERITY_RANK[INCIDENT_MIN_SEVERITY]
