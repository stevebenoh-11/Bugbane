"""Phase 6 contract: knowledge base (BUILD_PLAN 8.8) and incident reports (Scribe).

Owner of the implementation: `kb/fingerprint.py`, `kb/repo.py`, `scribe/report.py`. The main
session wires the KB into planning (boost the plan that resolved a similar incident), the Diagnoser
`kb_match` term and the API (`GET /api/kb`, incident `kb_match`, report.md, feedback).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal, Protocol

MATCH_THRESHOLD: Final = 0.75


@dataclass(frozen=True, slots=True)
class Fingerprint:
    root_service: str
    category: str
    signals: frozenset[str]  # anomalous signals, e.g. {"mem_mb", "p95_ms"}
    log_templates: frozenset[str]  # top <= 3 template ids, e.g. {"T12"}
    had_recent_deploy: bool

    def as_json(self) -> dict[str, Any]:
        return {
            "root_service": self.root_service,
            "category": self.category,
            "signals": sorted(self.signals),
            "log_templates": sorted(self.log_templates),
            "had_recent_deploy": self.had_recent_deploy,
        }


@dataclass(frozen=True, slots=True)
class KBEntryOut:
    id: int
    fingerprint: Fingerprint
    resolution_action_id: str | None
    success_count: int
    failure_count: int
    last_incident_id: int | None
    feedback_up: int
    feedback_down: int
    updated_at: datetime

    @property
    def success_rate(self) -> float | None:
        n = self.success_count + self.failure_count
        return self.success_count / n if n else None


@dataclass(frozen=True, slots=True)
class KBMatch:
    entry: KBEntryOut
    similarity: float  # >= MATCH_THRESHOLD


class KnowledgeBase(Protocol):
    async def best_match(self, fp: Fingerprint) -> KBMatch | None: ...

    async def record_outcome(
        self,
        fp: Fingerprint,
        incident_id: int,
        action_id: str,
        success: bool,
        ts: datetime,
    ) -> KBEntryOut:
        """Update the entry for (fingerprint, action) (similarity >= threshold and same action),
        or create one; success/failure counts, last incident."""
        ...

    async def record_feedback(
        self, incident_id: int, rating: Literal["up", "down"], ts: datetime
    ) -> None: ...

    async def list(self, limit: int = 50, offset: int = 0) -> tuple[list[KBEntryOut], int]: ...


ReportInput = Mapping[str, Any]  # see scribe/report.py `render_report` docstring
