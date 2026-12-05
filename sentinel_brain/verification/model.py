"""Phase 6 contract: post-action verification (BUILD_PLAN 8.7, D-006).

Owner of the implementation: `verification/criteria.py`, `verification/verifier.py`,
`db/verification_repo.py`. The Remediation agent (main session) calls `Verifier.verify` after every
successful action and decides: success -> RESOLVED, failed -> next plan, worse -> undo + next plan.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

Outcome = Literal["success", "failed", "worse"]
Op = Literal["<=", ">=", "=="]


@dataclass(frozen=True, slots=True)
class Criterion:
    """One success criterion on one service's signal. `target` is absolute (already resolved from
    the baseline, e.g. 1.2 x baseline p95 = 99.6 ms); health uses "healthy"."""

    service: str
    signal: str  # p95_ms | error_rate | health | mem_pct | mem_slope | critical_anomalies | ...
    op: Op
    target: float | str
    label: str  # human text, e.g. "orders p95 <= 1.2x baseline (99.6 ms)"


@dataclass(frozen=True, slots=True)
class CriterionResult:
    criterion: Criterion
    observed: float | str | None  # value over the window (e.g. median/last), None = no data
    passed: bool


@dataclass(frozen=True, slots=True)
class PreAction:
    """Telemetry captured just before the action ran: the reference for `worse`."""

    ts: datetime
    services: Mapping[str, Mapping[str, float | None]]  # service -> signal -> value
    health: Mapping[str, str]  # service -> healthy | unhealthy | down | unknown
    baseline: Mapping[str, Mapping[str, tuple[float, float]]]  # service -> signal -> (mean, std)


@dataclass(frozen=True, slots=True)
class VerificationResult:
    outcome: Outcome
    criteria: tuple[CriterionResult, ...]
    samples: Mapping[str, Sequence[tuple[str, float]]]  # "service.signal" -> [(iso ts, value)]
    started_at: datetime
    finished_at: datetime
    reason: str  # one line: which criteria failed / why it is worse

    def as_json(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "criteria": [
                {
                    "label": r.criterion.label,
                    "service": r.criterion.service,
                    "signal": r.criterion.signal,
                    "op": r.criterion.op,
                    "target": r.criterion.target,
                    "observed": r.observed,
                    "passed": r.passed,
                }
                for r in self.criteria
            ],
            "samples": {k: [list(p) for p in v] for k, v in self.samples.items()},
            "reason": self.reason,
        }


# Partial progress while the window runs (WebSocket `verification.update`).
ProgressCallback = Callable[[Mapping[str, Any]], Awaitable[None]]


class Verifier(Protocol):
    def capture(
        self, services: Sequence[str], now: datetime, *, incident_start: datetime | None = None
    ) -> PreAction:
        """Snapshot the given services right before an action. The baseline window ends before
        `incident_start` when given, so a long approval wait does not pollute it."""
        ...

    def criteria_for(
        self, action_id: str, params: Mapping[str, Any], root_service: str, pre: PreAction
    ) -> list[Criterion]:
        """Per-action criteria (D-006): isolation verifies the upstream user-facing service
        (gateway); restart/rollback/scale/memory verify the target service."""
        ...

    async def verify(
        self,
        action_id: str,
        params: Mapping[str, Any],
        root_service: str,
        pre: PreAction,
        *,
        window_s: float,
        on_progress: ProgressCallback | None = None,
    ) -> VerificationResult:
        """Wait for the target to be healthy (bounded), then observe `window_s` and decide."""
        ...


@dataclass(frozen=True, slots=True)
class VerificationRow:
    id: int
    action_pk: int
    window_s: int
    criteria: Sequence[Mapping[str, Any]]
    samples: Mapping[str, Any]
    pre_action: Mapping[str, Any]
    started_at: datetime
    finished_at: datetime | None
    outcome: Outcome | None  # None while pending


class VerificationStore(Protocol):
    async def start_verification(
        self,
        action_pk: int,
        window_s: int,
        criteria: Sequence[Mapping[str, Any]],
        pre_action: Mapping[str, Any],
        ts: datetime,
    ) -> VerificationRow: ...

    async def finish_verification(
        self, verification_pk: int, result: VerificationResult
    ) -> VerificationRow: ...

    async def list_verifications(self, incident_id: int) -> list[VerificationRow]: ...
