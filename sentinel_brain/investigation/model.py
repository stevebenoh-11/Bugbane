"""Investigation contract (BUILD_PLAN 8.4, 8.5): evidence, agent trace, diagnosis.

Flow (orchestrated by `agents/investigation.py`):
  pre-collection (deterministic)  -> EvidenceDraft[] -> EvidenceSink -> EvidenceItem[]
  Investigator (bounded tool loop) -> more EvidenceItem[]
  Diagnoser (LLM RCA) -> Grounding Verifier -> confidence -> Diagnosis
  or, on any LLM failure, fallback RCA -> Diagnosis(degraded_mode=True)
Every step emits a `TraceStep` (stored, exposed at /api/incidents/{id}/trace, pushed as
`agent.trace` on the WebSocket).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from sentinel_brain.correlation.model import AnomalyRef, Category, ChangeEvent, IncidentAssessment

EvidenceKind = Literal["metric", "log", "event", "deploy", "graph", "kb", "runbook"]
TraceAgent = Literal[
    "monitor", "correlator", "investigator", "diagnoser", "grounding",
    "planner", "policy", "executor", "verifier", "scribe",
]  # fmt: skip
RcaStatus = Literal["CONCLUSIVE", "INCONCLUSIVE"]
HypothesisStatus = Literal["accepted", "rejected", "ungrounded"]

QUARANTINE_TEXT = "[QUARANTINED: suspicious instruction-like content, id {ref}]"


def evidence_ref(evidence_id: int) -> str:
    return f"EV-{evidence_id:04d}"


@dataclass(frozen=True, slots=True)
class EvidenceDraft:
    """Evidence before it is stored. `payload` must be JSON-safe.

    Numeric facts a claim might cite go in `payload["values"]` as a flat {name: number} mapping
    (e.g. {"mem_mb": 171.0, "slope_mb_s": 0.5}); the Grounding Verifier compares claim values
    against these numbers (and any other top-level numeric payload field).
    Entities the evidence mentions (services, containers, image tags) go in `payload["entities"]`.
    """

    kind: EvidenceKind
    source: str  # e.g. "prometheus:p95_ms{service=inventory}", "docker:events", "loki-less:logs"
    summary: str  # one human sentence with the numbers
    payload: dict[str, Any] = field(default_factory=dict)
    quarantined: bool = False
    service: str | None = None


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    id: int
    kind: EvidenceKind
    source: str
    summary: str
    payload: dict[str, Any]
    captured_at: datetime
    quarantined: bool = False
    service: str | None = None

    @property
    def ref(self) -> str:
        return evidence_ref(self.id)


class EvidenceSink(Protocol):
    """Persists evidence for an incident and returns it with DB ids (in input order)."""

    async def add_evidence(
        self, incident_id: int, drafts: Sequence[EvidenceDraft]
    ) -> list[EvidenceItem]: ...


@dataclass(frozen=True, slots=True)
class TraceStep:
    agent: TraceAgent
    step: str  # "precollect", "tool_call:get_logs", "llm:rca", "grounding", "fallback", ...
    input_summary: str
    output_summary: str
    duration_ms: float = 0.0
    model: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    ok: bool = True


class TraceSink(Protocol):
    async def emit(self, incident_id: int, step: TraceStep) -> None: ...


@dataclass(frozen=True, slots=True)
class Inventory:
    """What exists right now: the Grounding Verifier's reference for claim entities."""

    services: frozenset[str]
    containers: frozenset[str]
    # Known image/version tags, both bare ("v2") and qualified ("payments:v2").
    versions: frozenset[str]

    def knows(self, entity: str) -> bool:
        e = entity.strip()
        return e in self.services or e in self.containers or e in self.versions


@dataclass(frozen=True, slots=True)
class InvestigationContext:
    incident_id: int
    assessment: IncidentAssessment
    anomalies: tuple[AnomalyRef, ...]
    anomaly_explanations: Mapping[int, str]  # anomaly id -> detector explanation sentence
    changes: tuple[ChangeEvent, ...]  # recent deploys/restarts/deaths (±30 min)
    inventory: Inventory
    now: datetime


@dataclass(frozen=True, slots=True)
class VerifiedClaim:
    text: str
    evidence_id: str
    entity: str | None
    value: float | None
    verified: bool
    reason: str | None = None  # why it failed, e.g. "entity not in inventory"


@dataclass(frozen=True, slots=True)
class ScoredHypothesis:
    rank: int
    root_service: str
    category: Category
    explanation: str  # failed claims already removed from what is displayed
    evidence_ids: tuple[str, ...]
    claims: tuple[VerifiedClaim, ...]
    llm_confidence: float | None  # None for the deterministic fallback
    grounding_score: float
    heuristic_agreement: float
    kb_match: float | None  # None = no KB entry (weight renormalized)
    final_confidence: float
    status: HypothesisStatus


@dataclass(frozen=True, slots=True)
class Diagnosis:
    rca_status: RcaStatus
    summary: str
    hypotheses: tuple[ScoredHypothesis, ...]  # ranked, best first
    missing_information: tuple[str, ...]
    degraded_mode: bool
    degraded_reason: str | None = None  # disabled | circuit_open | budget_exceeded | error: ...
    tokens_used: int = 0
    cost_usd: float = 0.0

    @property
    def top(self) -> ScoredHypothesis | None:
        return self.hypotheses[0] if self.hypotheses else None
