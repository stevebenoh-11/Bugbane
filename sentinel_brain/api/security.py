"""GET /api/security/events (viewer): the Security panel feed; contract in docs/API.md "Security"
(Phase 8). Read-only.

Sources, merged newest first:
  * `quarantine`: quarantined evidence rows (instruction-like telemetry the sanitizer withheld
    from the LLM, BUILD_PLAN 8.9);
  * `policy_denial` / `unknown_action`: `policy.decision` audit entries with `outcome: deny` or a
    `security_event`;
  * `ticket_rejected`: `action.executed` audit entries the executor refused for a ticket reason
    (bad signature, expired, unmanaged target), plus any `security.event` audit entry (except the
    planner's `quarantine` trail, D-062: it names evidence rows that are listed themselves).

`SEC-n` ids number the events oldest first (ts, then evidence before audit, then row id), so an
event keeps its id while newer ones arrive. `excerpt` is sanitized (control and zero-width
characters stripped, <= 200 chars); for quarantined logs it is the raw suspicious line, looked up
in the in-memory log store (the evidence row only keeps the placeholder), else null.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal, Protocol, cast, get_args

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel_brain.api.auth import require_viewer
from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.ids import format_id
from sentinel_brain.api.incidents import MAX_LIMIT
from sentinel_brain.api.remediation_common import store_errors
from sentinel_brain.api.state import AppState, get_state, iso_z
from sentinel_brain.collectors.model import LogTemplateHit
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.db.models import AuditLog, Evidence
from sentinel_brain.investigation.sanitize import is_suspicious, normalize_line

SecurityKind = Literal["quarantine", "policy_denial", "unknown_action", "ticket_rejected"]
SECURITY_KINDS: Final[frozenset[str]] = frozenset(get_args(SecurityKind))
SEC_PREFIX: Final = "SEC"
DEFAULT_LIMIT: Final = 50
EXCERPT_MAX: Final = 200
MAX_RULES: Final = 10
AUDIT_EVENTS: Final = ("policy.decision", "action.executed", "security.event")
# Executor refusal codes that mean "this ticket was not acceptable" (docs/API.md "Executor").
TICKET_REJECTION_CODES: Final = frozenset(
    {"bad_signature", "ticket_expired", "unmanaged_target", "ticket_replayed", "invalid_ticket"}
)
SOURCE_EVIDENCE: Final = 0
SOURCE_AUDIT: Final = 1
APP_STATE_ATTR: Final = "security_events"  # app.state attribute holding the source
LEVEL_RANK: Final[dict[str, int]] = {"DEBUG": 0, "INFO": 1, "WARNING": 2, "ERROR": 3, "CRITICAL": 4}

router = APIRouter(
    prefix="/api/security", tags=["security"], dependencies=[Depends(require_viewer)]
)

StateDep = Annotated[AppState, Depends(get_state)]


@dataclass(frozen=True, slots=True)
class SecurityRecord:
    ts: datetime
    source: int  # SOURCE_EVIDENCE | SOURCE_AUDIT (tie-break order)
    pk: int  # evidence id or audit seq
    kind: SecurityKind
    incident_id: str | None
    service: str | None
    summary: str
    matched_rules: tuple[str, ...] = ()
    excerpt: str | None = None
    evidence_id: str | None = None
    audit_seq: int | None = None


class SecurityEventSource(Protocol):
    async def records(self) -> list[SecurityRecord]:
        """Every security record, in any order."""
        ...


# ---- row -> record -------------------------------------------------------------------------------


def _aware(ts: datetime) -> datetime:
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)


def clean(text: object, limit: int = EXCERPT_MAX) -> str:
    """Control/zero-width/bidi characters stripped, whitespace collapsed, <= limit chars."""
    return normalize_line(str(text), max_chars=limit)


def _rules(values: object) -> tuple[str, ...]:
    if not isinstance(values, list | tuple):
        return ()
    return tuple(clean(v, 120) for v in values if isinstance(v, str) and v.strip())[:MAX_RULES]


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def quarantine_record(
    *,
    evidence_pk: int,
    incident_pk: int,
    kind: str,
    source: str,
    payload: Mapping[str, Any] | None,
    captured_at: datetime,
    service: str | None,
) -> SecurityRecord:
    body = payload if isinstance(payload, Mapping) else {}
    what = "log line" if kind == "log" else f"{kind} text"
    return SecurityRecord(
        ts=_aware(captured_at),
        source=SOURCE_EVIDENCE,
        pk=evidence_pk,
        kind="quarantine",
        incident_id=format_id("INC", incident_pk),
        service=service,
        summary=clean(f"Instruction-like {what} quarantined ({source})"),
        matched_rules=_rules(body.get("quarantine_reasons")),
        evidence_id=format_id("EV", evidence_pk),
    )


def _params_service(params: object) -> str | None:
    if not isinstance(params, Mapping):
        return None
    return _str(params.get("service")) or _str(params.get("target"))


def _policy_record(seq: int, ts: datetime, payload: Mapping[str, Any]) -> SecurityRecord | None:
    flagged = payload.get("security_event")
    if payload.get("outcome") != "deny" and flagged is None:
        return None
    kind: SecurityKind = (
        cast(SecurityKind, flagged)
        if isinstance(flagged, str) and flagged in SECURITY_KINDS and flagged != "quarantine"
        else "policy_denial"
    )
    action = clean(payload.get("action") or "?", 64)
    params = payload.get("params")
    service = _params_service(params)
    if kind == "unknown_action":
        summary = f"Unknown action {action!r} blocked by policy"
    else:
        summary = f"Policy denied {action}" + (f" on {service}" if service else "")
    origin = _str(payload.get("origin"))
    if origin:
        summary += f" (origin: {origin})"
    try:
        shown = json.dumps(params if isinstance(params, Mapping) else {}, sort_keys=True)
    except (TypeError, ValueError):
        shown = "{}"
    return SecurityRecord(
        ts=_aware(ts),
        source=SOURCE_AUDIT,
        pk=seq,
        kind=kind,
        incident_id=_str(payload.get("incident_id")),
        service=service,
        summary=clean(summary),
        matched_rules=_rules(payload.get("reasons")),
        excerpt=clean(f"{action} {shown}"),
        audit_seq=seq,
    )


def _ticket_record(seq: int, ts: datetime, payload: Mapping[str, Any]) -> SecurityRecord | None:
    error = _str(payload.get("error"))
    if payload.get("status") != "failed" or error is None:
        return None
    code = error.split(":", 1)[0].strip()
    if code not in TICKET_REJECTION_CODES:
        return None
    ticket = clean(payload.get("ticket_id") or "ticket", 64)
    return SecurityRecord(
        ts=_aware(ts),
        source=SOURCE_AUDIT,
        pk=seq,
        kind="ticket_rejected",
        incident_id=_str(payload.get("incident_id")),
        service=_params_service(payload.get("params")),
        summary=clean(f"Executor rejected {ticket}: {code}"),
        matched_rules=(f"executor:{code}",),
        excerpt=clean(error),
        audit_seq=seq,
    )


def _generic_record(seq: int, ts: datetime, payload: Mapping[str, Any]) -> SecurityRecord | None:
    kind = payload.get("kind")
    if not isinstance(kind, str) or kind not in SECURITY_KINDS:
        return None
    if kind == "quarantine" and payload.get("evidence_ids"):
        return None  # the audit trail of quarantined evidence rows, which are listed themselves
    return SecurityRecord(
        ts=_aware(ts),
        source=SOURCE_AUDIT,
        pk=seq,
        kind=cast(SecurityKind, kind),
        incident_id=_str(payload.get("incident_id")),
        service=_str(payload.get("service")),
        summary=clean(payload.get("summary") or f"Security event: {kind}"),
        matched_rules=_rules(payload.get("matched_rules")),
        excerpt=clean(payload["excerpt"]) if _str(payload.get("excerpt")) else None,
        evidence_id=_str(payload.get("evidence_id")),
        audit_seq=seq,
    )


def audit_record(
    seq: int, ts: datetime, event: str, payload: Mapping[str, Any] | None
) -> SecurityRecord | None:
    """The security record of one audit entry, or None when it is not a security event."""
    body = payload if isinstance(payload, Mapping) else {}
    if event == "policy.decision":
        return _policy_record(seq, ts, body)
    if event == "action.executed":
        return _ticket_record(seq, ts, body)
    if event == "security.event":
        return _generic_record(seq, ts, body)
    return None


# ---- the database source ------------------------------------------------------------------------


class SqlSecurityEvents:
    """`SecurityEventSource` over the `evidence` and `audit_log` tables."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker

    async def records(self) -> list[SecurityRecord]:
        async with self._sm() as session:
            evidence = (
                await session.execute(
                    select(
                        Evidence.id,
                        Evidence.incident_id,
                        Evidence.kind,
                        Evidence.source,
                        Evidence.payload,
                        Evidence.captured_at,
                        Evidence.service,
                    ).where(Evidence.quarantined)
                )
            ).all()
            audit = (
                await session.execute(
                    select(AuditLog.seq, AuditLog.ts, AuditLog.event, AuditLog.payload).where(
                        AuditLog.event.in_(AUDIT_EVENTS)
                    )
                )
            ).all()
        out = [
            quarantine_record(
                evidence_pk=row.id,
                incident_pk=row.incident_id,
                kind=row.kind,
                source=row.source,
                payload=row.payload,
                captured_at=row.captured_at,
                service=row.service,
            )
            for row in evidence
        ]
        for row in audit:
            rec = audit_record(row.seq, row.ts, row.event, row.payload)
            if rec is not None:
                out.append(rec)
        return out


def get_source(request: Request, state: StateDep) -> SecurityEventSource:
    """`app.state.security_events` when wired at startup (or by tests); else a SQL source over the
    incident repository's sessionmaker, cached there; 503 without persistence."""
    source = getattr(request.app.state, APP_STATE_ATTR, None)
    if source is not None:
        return cast(SecurityEventSource, source)
    sessionmaker = getattr(state.repo, "_sm", None) if state.repo is not None else None
    if not isinstance(sessionmaker, async_sessionmaker):
        raise ApiError(
            503, "dependency_unavailable", "persistence is not available", {"component": "db"}
        )
    sql = SqlSecurityEvents(sessionmaker)
    setattr(request.app.state, APP_STATE_ATTR, sql)
    return sql


SourceDep = Annotated[SecurityEventSource, Depends(get_source)]


# ---- excerpts and numbering ---------------------------------------------------------------------


def log_excerpt(store: TelemetryStore, service: str | None, around: datetime) -> str | None:
    """The suspicious raw log line of `service` near `around`, sanitized: the most severe level
    first (the planted ERROR line rather than the access-log line of the request that planted
    it), then the closest in time."""
    if not service:
        return None
    hits: Iterable[LogTemplateHit] = (
        *store.templates(service),
        *store.log_hits(limit=10_000, service=service),
        *store.instruction_hits(service),
    )
    suspicious = [h for h in hits if h.example and is_suspicious(h.example) is not None]
    if not suspicious:
        return None
    best = min(
        suspicious,
        key=lambda h: (
            -LEVEL_RANK.get(h.level.upper(), 0),
            abs((_aware(h.ts) - around).total_seconds()),
            -h.ts.timestamp(),
        ),
    )
    return clean(best.example)


def number(records: Sequence[SecurityRecord]) -> list[tuple[str, SecurityRecord]]:
    """(SEC id, record), newest first; ids count oldest first."""
    ordered = sorted(records, key=lambda r: (r.ts, r.source, r.pk))
    return [(format_id(SEC_PREFIX, i + 1), r) for i, r in enumerate(ordered)][::-1]


# ---- API -----------------------------------------------------------------------------------------


class SecurityEventOut(BaseModel):
    id: str
    ts: str
    kind: SecurityKind
    incident_id: str | None
    evidence_id: str | None
    service: str | None
    summary: str
    matched_rules: list[str]
    excerpt: str | None
    audit_seq: int | None


class SecurityEventList(BaseModel):
    items: list[SecurityEventOut]
    total: int


def event_out(sec_id: str, rec: SecurityRecord, store: TelemetryStore) -> SecurityEventOut:
    excerpt = rec.excerpt
    if excerpt is None and rec.kind == "quarantine":
        excerpt = log_excerpt(store, rec.service, rec.ts)
    return SecurityEventOut(
        id=sec_id,
        ts=iso_z(rec.ts),
        kind=rec.kind,
        incident_id=rec.incident_id,
        evidence_id=rec.evidence_id,
        service=rec.service,
        summary=rec.summary,
        matched_rules=list(rec.matched_rules),
        excerpt=excerpt,
        audit_seq=rec.audit_seq,
    )


@router.get("/events", response_model=SecurityEventList)
async def list_security_events(
    state: StateDep,
    source: SourceDep,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SecurityEventList:
    """Quarantined telemetry, policy denials and rejected tickets, newest first."""
    with store_errors("security events"):
        records = await source.records()
    numbered = number(records)
    page = numbered[offset : offset + limit]
    return SecurityEventList(
        items=[event_out(sec_id, rec, state.store) for sec_id, rec in page],
        total=len(numbered),
    )
