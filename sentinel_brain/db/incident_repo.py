"""Incident and anomaly persistence (Phase 3) plus the API read models.

Every public method runs in its own short transaction, so the Monitor agent can call them between
ticks without holding a session. Write methods return the correlation contract types
(`AnomalyRef`, `IncidentRef`); read methods return pydantic models whose field names match
docs/API.md exactly (`AnomalyOut`, `IncidentSummary`, `IncidentDetail`).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import datetime
from typing import Any, Final, Literal, cast

from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, Select, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel_brain.agents.state_machine import check_transition
from sentinel_brain.api.ids import format_id
from sentinel_brain.api.state import iso_z
from sentinel_brain.correlation.graph import BlastRadius
from sentinel_brain.correlation.model import (
    TERMINAL_STATES,
    AnomalyRef,
    IncidentAssessment,
    IncidentRef,
)
from sentinel_brain.db.models import (
    TIMELINE_KINDS,
    TIMELINE_MESSAGE_LEN,
    Anomaly,
    Incident,
    IncidentAnomaly,
    IncidentEvent,
)
from sentinel_brain.detection.model import AnomalyCandidate, AnomalyKind, DetectorName, Severity

ANOMALY_PREFIX: Final = "AN"
INCIDENT_PREFIX: Final = "INC"
TITLE_LEN: Final = 255

IncidentSort = Literal["priority", "opened_at"]

# Timeline kind written when an incident enters a state (override with `transition(kind=...)`).
STATE_TIMELINE_KIND: Final[dict[str, str]] = {
    "INVESTIGATING": "investigating",
    "DIAGNOSED": "diagnosed",
    "AWAITING_APPROVAL": "approval_requested",
    "REMEDIATING": "executed",
    "VERIFYING": "verifying",
    "RESOLVED": "resolved",
    "ESCALATED": "escalated",
    "FAILED": "escalated",
}


class NotFoundError(LookupError):
    """The anomaly or incident id does not exist."""


# --- read models (docs/API.md) -------------------------------------------------------------------


class BaselineOut(BaseModel):
    mean: float
    std: float | None


class AnomalyOut(BaseModel):
    id: str
    service: str
    signal: str
    detector: str
    kind: str
    value: float | None
    baseline: BaselineOut | None
    threshold: float | None
    score: float | None
    severity: str
    eta_s: float | None
    explanation: str
    started_at: str
    ended_at: str | None
    incident_id: str | None


class IncidentSummary(BaseModel):
    id: str
    title: str
    state: str
    severity: str
    priority_score: float
    priority_breakdown: dict[str, float]
    root_service: str | None
    category: str | None
    confidence: float | None
    affected_services: list[str]
    opened_at: str
    resolved_at: str | None
    mttd_s: float | None
    mttr_s: float | None
    degraded_mode: bool
    security_flag: bool
    attempts: int
    tokens_used: int
    llm_cost_usd: float


class TimelineItem(BaseModel):
    ts: str
    kind: str
    message: str
    ref: str | None


class RootCandidateOut(BaseModel):
    service: str
    rank: int
    score: float
    reasons: list[str]


def _no_feedback() -> dict[str, Any]:
    return {"rating": None}


class IncidentDetail(IncidentSummary):
    timeline: list[TimelineItem]
    root_candidates: list[RootCandidateOut]
    anomalies: list[AnomalyOut]
    # Filled by later phases (evidence/RCA 4, plans/actions/approvals 5, verification/KB 6).
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    hypotheses: list[dict[str, Any]] = Field(default_factory=list)
    rca_status: str | None = None
    missing_information: list[str] = Field(default_factory=list)
    plans: list[dict[str, Any]] = Field(default_factory=list)
    actions: list[dict[str, Any]] = Field(default_factory=list)
    approvals: list[dict[str, Any]] = Field(default_factory=list)
    verifications: list[dict[str, Any]] = Field(default_factory=list)
    kb_match: dict[str, Any] | None = None
    feedback: dict[str, Any] = Field(default_factory=_no_feedback)


# --- conversions -------------------------------------------------------------------------------


def _finite(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return value


def _explanation_json(c: AnomalyCandidate) -> dict[str, Any]:
    return {"text": c.explanation, "baseline_std": c.baseline_std, "details": dict(c.details)}


def _explanation_text(row: Anomaly) -> str:
    text = row.explanation.get("text") if isinstance(row.explanation, Mapping) else None
    if isinstance(text, str) and text:
        return text
    return f"{row.signal} anomaly on {row.service} ({row.detector})"


def _anomaly_ref(row: Anomaly) -> AnomalyRef:
    return AnomalyRef(
        id=row.id,
        service=row.service,
        signal=row.signal,
        detector=cast(DetectorName, row.detector),
        kind=cast(AnomalyKind, row.kind),
        severity=cast(Severity, row.severity),
        score=row.score,
        started_at=row.started_at,
        ended_at=row.ended_at,
    )


def _baseline_out(row: Anomaly) -> BaselineOut | None:
    mean = _finite(row.baseline)
    if mean is None:
        return None
    std = row.explanation.get("baseline_std") if isinstance(row.explanation, Mapping) else None
    return BaselineOut(mean=mean, std=_finite(std) if isinstance(std, int | float) else None)


def _anomaly_out(row: Anomaly, incident_id: int | None) -> AnomalyOut:
    return AnomalyOut(
        id=format_id(ANOMALY_PREFIX, row.id),
        service=row.service,
        signal=row.signal,
        detector=row.detector,
        kind=row.kind,
        value=_finite(row.value),
        baseline=_baseline_out(row),
        threshold=_finite(row.threshold),
        score=_finite(row.score),
        severity=row.severity,
        eta_s=_finite(row.eta_s) if row.kind == "predicted" else None,
        explanation=_explanation_text(row),
        started_at=iso_z(row.started_at),
        ended_at=iso_z(row.ended_at) if row.ended_at is not None else None,
        incident_id=format_id(INCIDENT_PREFIX, incident_id) if incident_id is not None else None,
    )


def _summary_fields(row: Incident) -> dict[str, Any]:
    return {
        "id": format_id(INCIDENT_PREFIX, row.id),
        "title": row.title,
        "state": row.state,
        "severity": row.severity,
        "priority_score": row.priority_score,
        "priority_breakdown": dict(row.priority_breakdown or {}),
        "root_service": row.root_service,
        "category": row.category,
        "confidence": row.confidence,
        "affected_services": list(row.affected_services or []),
        "opened_at": iso_z(row.opened_at),
        "resolved_at": iso_z(row.resolved_at) if row.resolved_at is not None else None,
        "mttd_s": row.mttd_s,
        "mttr_s": row.mttr_s,
        "degraded_mode": row.degraded_mode,
        "security_flag": row.security_flag,
        "attempts": row.attempts,
        "tokens_used": row.tokens_used,
        "llm_cost_usd": row.llm_cost_usd,
    }


def _summary(row: Incident) -> IncidentSummary:
    return IncidentSummary(**_summary_fields(row))


def _root_candidates_json(a: IncidentAssessment) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for rc in a.root_candidates:
        item = asdict(rc)
        item["reasons"] = list(rc.reasons)
        out.append(item)
    return out


def _apply_assessment(row: Incident, a: IncidentAssessment) -> None:
    row.title = a.title[:TITLE_LEN]
    row.severity = a.severity
    row.category = a.category
    row.root_service = a.root_service
    row.root_candidates = _root_candidates_json(a)
    row.affected_services = list(a.affected_services)
    row.priority_score = float(a.priority_score)
    row.priority_breakdown = {k: float(v) for k, v in a.priority_breakdown.items()}


def _check_kind(kind: str) -> None:
    if kind not in TIMELINE_KINDS:
        raise ValueError(f"unknown timeline kind {kind!r}; allowed: {', '.join(TIMELINE_KINDS)}")


def _event(
    incident_id: int, ts: datetime, kind: str, message: str, ref: str | None
) -> IncidentEvent:
    _check_kind(kind)
    return IncidentEvent(
        incident_id=incident_id, ts=ts, kind=kind, message=message[:TIMELINE_MESSAGE_LEN], ref=ref
    )


def _correlated_message(n: int, root: str | None) -> str:
    grouped = f"{n} anomal{'y' if n == 1 else 'ies'} grouped"
    return f"{grouped}; root candidate {root}" if root else f"{grouped}; no root candidate"


def _priority_order(stmt: Select[Incident]) -> Select[Incident]:
    return stmt.order_by(
        Incident.priority_score.desc(), Incident.opened_at.desc(), Incident.id.desc()
    )


def _active() -> ColumnElement[bool]:
    return Incident.state.not_in(sorted(TERMINAL_STATES))


# --- repository --------------------------------------------------------------------------------


class IncidentRepo:
    """Anomaly/incident persistence over an async sessionmaker (PostgreSQL or SQLite)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker

    # ---- anomalies ----

    async def open_anomaly(self, c: AnomalyCandidate, started_at: datetime) -> AnomalyRef:
        async with self._sm() as session, session.begin():
            row = Anomaly(
                service=c.service,
                signal=c.signal,
                detector=c.detector,
                kind=c.kind,
                value=c.value,
                baseline=c.baseline_mean,
                threshold=c.threshold,
                score=c.score,
                severity=c.severity,
                eta_s=c.eta_s,
                explanation=_explanation_json(c),
                started_at=started_at,
            )
            session.add(row)
            await session.flush()
            return _anomaly_ref(row)

    async def update_anomaly(self, anomaly_id: int, c: AnomalyCandidate) -> AnomalyRef:
        async with self._sm() as session, session.begin():
            row = await self._anomaly(session, anomaly_id)
            row.kind = c.kind
            row.value = c.value
            row.baseline = c.baseline_mean
            row.threshold = c.threshold
            row.score = c.score
            row.severity = c.severity
            row.eta_s = c.eta_s
            row.explanation = _explanation_json(c)
            return _anomaly_ref(row)

    async def close_anomaly(self, anomaly_id: int, ended_at: datetime) -> AnomalyRef:
        async with self._sm() as session, session.begin():
            row = await self._anomaly(session, anomaly_id)
            row.ended_at = ended_at
            return _anomaly_ref(row)

    async def close_all_open_anomalies(self, ended_at: datetime) -> int:
        """Close every anomaly still open (startup cleanup: the detectors' state was lost)."""
        async with self._sm() as session, session.begin():
            ids = list(await session.scalars(select(Anomaly.id).where(Anomaly.ended_at.is_(None))))
            if ids:
                await session.execute(
                    update(Anomaly).where(Anomaly.id.in_(ids)).values(ended_at=ended_at)
                )
            return len(ids)

    # ---- incidents (writes) ----

    async def active_incidents(self) -> list[IncidentRef]:
        """Incidents not in a terminal state, oldest first, each with its anomalies."""
        async with self._sm() as session:
            rows = list(
                await session.scalars(select(Incident).where(_active()).order_by(Incident.id))
            )
            linked = await self._linked_anomalies(session, [r.id for r in rows])
        return [
            IncidentRef(
                id=r.id,
                state=r.state,
                opened_at=r.opened_at,
                anomalies=tuple(_anomaly_ref(a) for a in linked.get(r.id, [])),
            )
            for r in rows
        ]

    async def create_incident(
        self,
        a: IncidentAssessment,
        anomaly_ids: Sequence[int],
        opened_at: datetime,
        mttd_s: float | None,
    ) -> IncidentRef:
        """New OPEN incident linked to `anomaly_ids`; timeline: one `detected` per anomaly (at its
        start) and one `correlated` (at `opened_at`)."""
        async with self._sm() as session, session.begin():
            anomalies = await self._anomalies(session, anomaly_ids)
            row = Incident(state="OPEN", opened_at=opened_at, mttd_s=mttd_s)
            _apply_assessment(row, a)
            session.add(row)
            await session.flush()
            for an in anomalies:
                session.add(IncidentAnomaly(incident_id=row.id, anomaly_id=an.id))
                session.add(
                    _event(
                        row.id,
                        an.started_at,
                        "detected",
                        _explanation_text(an),
                        format_id(ANOMALY_PREFIX, an.id),
                    )
                )
            session.add(
                _event(
                    row.id,
                    opened_at,
                    "correlated",
                    _correlated_message(len(anomalies), a.root_service),
                    None,
                )
            )
            return IncidentRef(
                id=row.id,
                state=row.state,
                opened_at=row.opened_at,
                anomalies=tuple(_anomaly_ref(an) for an in anomalies),
            )

    async def attach_anomaly(self, incident_id: int, anomaly_id: int, ts: datetime) -> None:
        """Link an anomaly to an existing incident (+ `detected` entry). No-op if already linked."""
        async with self._sm() as session, session.begin():
            await self._incident(session, incident_id)
            an = await self._anomaly(session, anomaly_id)
            if await session.get(IncidentAnomaly, (incident_id, anomaly_id)) is not None:
                return
            session.add(IncidentAnomaly(incident_id=incident_id, anomaly_id=anomaly_id))
            session.add(
                _event(
                    incident_id,
                    ts,
                    "detected",
                    _explanation_text(an),
                    format_id(ANOMALY_PREFIX, an.id),
                )
            )

    async def save_assessment(self, incident_id: int, a: IncidentAssessment) -> None:
        async with self._sm() as session, session.begin():
            _apply_assessment(await self._incident(session, incident_id), a)

    async def add_timeline(
        self,
        incident_id: int,
        ts: datetime,
        kind: str,
        message: str,
        ref: str | None = None,
    ) -> None:
        """Append a timeline entry. ValueError for a kind not in docs/API.md."""
        _check_kind(kind)
        async with self._sm() as session, session.begin():
            await self._incident(session, incident_id)
            session.add(_event(incident_id, ts, kind, message, ref))

    async def transition(
        self,
        incident_id: int,
        to_state: str,
        ts: datetime,
        message: str,
        *,
        kind: str | None = None,
        ref: str | None = None,
    ) -> None:
        """Validate and persist a state change plus its timeline entry (default kind from
        STATE_TIMELINE_KIND). RESOLVED sets `resolved_at = ts` and `mttr_s = ts - opened_at`.
        Raises InvalidTransition (nothing written) or NotFoundError."""
        entry_kind = kind or STATE_TIMELINE_KIND.get(to_state)
        if entry_kind is None:
            raise ValueError(f"no timeline kind for state {to_state!r}")
        _check_kind(entry_kind)
        async with self._sm() as session, session.begin():
            row = await self._incident(session, incident_id, for_update=True)
            check_transition(row.state, to_state)
            row.state = to_state
            if to_state == "RESOLVED":
                row.resolved_at = ts
                row.mttr_s = round(max(0.0, (ts - row.opened_at).total_seconds()), 3)
            session.add(_event(incident_id, ts, entry_kind, message, ref))

    # ---- reads for the API ----

    async def anomaly_out(self, anomaly_id: int) -> AnomalyOut:
        async with self._sm() as session:
            row = await self._anomaly(session, anomaly_id)
            links = await self._incident_of(session, [row.id])
        return _anomaly_out(row, links.get(row.id))

    async def incident_summary(self, incident_id: int) -> IncidentSummary:
        async with self._sm() as session:
            return _summary(await self._incident(session, incident_id))

    async def incident_detail(self, incident_id: int) -> IncidentDetail:
        async with self._sm() as session:
            row = await self._incident(session, incident_id)
            events = list(
                await session.scalars(
                    select(IncidentEvent)
                    .where(IncidentEvent.incident_id == incident_id)
                    .order_by(IncidentEvent.ts, IncidentEvent.id)
                )
            )
            anomalies = (await self._linked_anomalies(session, [incident_id])).get(incident_id, [])
            links = await self._incident_of(session, [an.id for an in anomalies])
        return IncidentDetail(
            **_summary_fields(row),
            timeline=[
                TimelineItem(ts=iso_z(e.ts), kind=e.kind, message=e.message, ref=e.ref)
                for e in events
            ],
            root_candidates=[
                RootCandidateOut.model_validate(rc) for rc in (row.root_candidates or [])
            ],
            anomalies=[_anomaly_out(an, links.get(an.id)) for an in anomalies],
            rca_status=row.rca_status,
            feedback=row.feedback if row.feedback is not None else _no_feedback(),
        )

    async def list_anomalies(
        self,
        *,
        open_only: bool | None = None,
        service: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[AnomalyOut], int]:
        """Newest first. `open_only`: True = still open, False = closed, None = all."""
        conds: list[Any] = []
        if open_only is True:
            conds.append(Anomaly.ended_at.is_(None))
        elif open_only is False:
            conds.append(Anomaly.ended_at.is_not(None))
        if service:
            conds.append(Anomaly.service == service)
        async with self._sm() as session:
            total = await session.scalar(select(func.count(Anomaly.id)).where(*conds)) or 0
            rows = list(
                await session.scalars(
                    select(Anomaly)
                    .where(*conds)
                    .order_by(Anomaly.started_at.desc(), Anomaly.id.desc())
                    .limit(limit)
                    .offset(offset)
                )
            )
            links = await self._incident_of(session, [r.id for r in rows])
        return [_anomaly_out(r, links.get(r.id)) for r in rows], total

    async def list_incidents(
        self,
        *,
        states: Sequence[str] | None = None,
        sort: IncidentSort = "priority",
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[IncidentSummary], int]:
        """`priority`: priority_score desc, then opened_at desc; `opened_at`: newest first."""
        conds: list[Any] = []
        if states:
            conds.append(Incident.state.in_(list(states)))
        stmt = select(Incident).where(*conds)
        if sort == "priority":
            stmt = _priority_order(stmt)
        else:
            stmt = stmt.order_by(Incident.opened_at.desc(), Incident.id.desc())
        async with self._sm() as session:
            total = await session.scalar(select(func.count(Incident.id)).where(*conds)) or 0
            rows = list(await session.scalars(stmt.limit(limit).offset(offset)))
        return [_summary(r) for r in rows], total

    async def open_incident_index(self) -> dict[str, str]:
        """service -> id of the highest-priority active incident affecting it (root, affected
        services or a linked anomaly's service)."""
        async with self._sm() as session:
            rows = list(await session.scalars(_priority_order(select(Incident).where(_active()))))
            linked = await self._linked_anomalies(session, [r.id for r in rows])
        index: dict[str, str] = {}
        for r in rows:
            public = format_id(INCIDENT_PREFIX, r.id)
            services = [*([r.root_service] if r.root_service else []), *r.affected_services]
            services += [an.service for an in linked.get(r.id, [])]
            for svc in services:
                index.setdefault(svc, public)
        return index

    async def top_blast_radius(self) -> BlastRadius | None:
        """Blast radius of the highest-priority active incident that names a service."""
        async with self._sm() as session:
            rows = list(await session.scalars(_priority_order(select(Incident).where(_active()))))
        for r in rows:
            root = r.root_service or next(iter(r.affected_services or []), None)
            if root is None:
                continue
            affected = list(dict.fromkeys(s for s in r.affected_services if s != root))
            return BlastRadius(
                incident_id=format_id(INCIDENT_PREFIX, r.id), root=root, affected=affected
            )
        return None

    # ---- helpers ----

    @staticmethod
    async def _anomaly(session: AsyncSession, anomaly_id: int) -> Anomaly:
        row = await session.get(Anomaly, anomaly_id)
        if row is None:
            raise NotFoundError(f"anomaly {anomaly_id} not found")
        return row

    @staticmethod
    async def _anomalies(session: AsyncSession, anomaly_ids: Sequence[int]) -> list[Anomaly]:
        wanted = list(dict.fromkeys(anomaly_ids))
        if not wanted:
            return []
        rows = list(
            await session.scalars(
                select(Anomaly)
                .where(Anomaly.id.in_(wanted))
                .order_by(Anomaly.started_at, Anomaly.id)
            )
        )
        missing = sorted(set(wanted) - {r.id for r in rows})
        if missing:
            raise NotFoundError(f"anomalies not found: {missing}")
        return rows

    @staticmethod
    async def _incident(
        session: AsyncSession, incident_id: int, *, for_update: bool = False
    ) -> Incident:
        stmt = select(Incident).where(Incident.id == incident_id)
        if for_update:
            stmt = stmt.with_for_update()
        row = await session.scalar(stmt)
        if row is None:
            raise NotFoundError(f"incident {incident_id} not found")
        return row

    @staticmethod
    async def _linked_anomalies(
        session: AsyncSession, incident_ids: Sequence[int]
    ) -> dict[int, list[Anomaly]]:
        """incident id -> its anomalies, oldest first."""
        if not incident_ids:
            return {}
        result = await session.execute(
            select(IncidentAnomaly.incident_id, Anomaly)
            .join(Anomaly, Anomaly.id == IncidentAnomaly.anomaly_id)
            .where(IncidentAnomaly.incident_id.in_(list(incident_ids)))
            .order_by(Anomaly.started_at, Anomaly.id)
        )
        out: dict[int, list[Anomaly]] = {}
        for incident_id, anomaly in result:
            out.setdefault(incident_id, []).append(anomaly)
        return out

    @staticmethod
    async def _incident_of(session: AsyncSession, anomaly_ids: Sequence[int]) -> dict[int, int]:
        """anomaly id -> newest incident it is linked to."""
        if not anomaly_ids:
            return {}
        result = await session.execute(
            select(IncidentAnomaly.anomaly_id, func.max(IncidentAnomaly.incident_id))
            .where(IncidentAnomaly.anomaly_id.in_(list(anomaly_ids)))
            .group_by(IncidentAnomaly.anomaly_id)
        )
        return {a: i for a, i in result if i is not None}


__all__ = [
    "STATE_TIMELINE_KIND",
    "AnomalyOut",
    "BaselineOut",
    "IncidentDetail",
    "IncidentRepo",
    "IncidentSort",
    "IncidentSummary",
    "NotFoundError",
    "RootCandidateOut",
    "TimelineItem",
]
