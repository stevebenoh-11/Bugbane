"""Correlation contract (BUILD_PLAN 8.3): inputs are persisted anomalies/incidents (with DB ids),
outputs are the grouping decision and the deterministic incident assessment.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal

from sentinel_brain.detection.model import AnomalyKind, DetectorName, Severity

Category = Literal[
    "resource_exhaustion",
    "bad_deployment",
    "dependency_failure",
    "traffic_surge",
    "crash",
    "db_issue",
    "config_error",
    "unknown",
]
ChangeKind = Literal["deploy", "version_change", "start", "restart", "die", "oom"]

TERMINAL_STATES: Final[frozenset[str]] = frozenset({"RESOLVED", "ESCALATED", "FAILED"})


@dataclass(frozen=True, slots=True)
class AnomalyRef:
    id: int
    service: str
    signal: str
    detector: DetectorName
    kind: AnomalyKind
    severity: Severity
    score: float
    started_at: datetime
    ended_at: datetime | None = None  # None = still open
    eta_s: float | None = None  # predicted anomalies: seconds to exhaustion when last computed

    @property
    def is_open(self) -> bool:
        return self.ended_at is None


@dataclass(frozen=True, slots=True)
class IncidentRef:
    id: int
    state: str
    opened_at: datetime
    anomalies: tuple[AnomalyRef, ...]

    @property
    def services(self) -> frozenset[str]:
        return frozenset(a.service for a in self.anomalies)

    @property
    def is_active(self) -> bool:
        return self.state not in TERMINAL_STATES


@dataclass(frozen=True, slots=True)
class ChangeEvent:
    """A recent change to a service: input to the 'recent deploy or container event' heuristic."""

    ts: datetime
    service: str
    kind: ChangeKind
    detail: str


@dataclass(frozen=True, slots=True)
class RootCandidate:
    service: str
    rank: int  # 1 = most likely
    score: float  # 0..1
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class IncidentAssessment:
    """Deterministic view of an incident; recomputed whenever its anomaly set changes."""

    title: str
    severity: Severity
    category: Category
    root_service: str | None
    root_candidates: tuple[RootCandidate, ...]
    affected_services: tuple[str, ...]  # root first, then the rest sorted
    priority_score: float  # 0..100
    priority_breakdown: dict[str, float]  # severity, criticality, blast_radius, user_facing
