"""GET /api/incidents, GET /api/incidents/{id} (Phase 3), GET /api/incidents/{id}/trace
(Phase 4), GET /api/incidents/{id}/report.md and POST /api/incidents/{id}/feedback (Phase 6);
contract in docs/API.md."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, StringConstraints
from sqlalchemy.exc import SQLAlchemyError

from sentinel_brain.agents.state_machine import INCIDENT_STATES
from sentinel_brain.api.auth import OperatorDep, require_viewer
from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.ids import format_id, parse_id
from sentinel_brain.api.prediction import prediction_out
from sentinel_brain.api.remediation_common import action_out, approval_out, plan_out
from sentinel_brain.api.state import AppState, get_state, iso_z, require_repo
from sentinel_brain.db.incident_repo import (
    INCIDENT_PREFIX,
    IncidentDetail,
    IncidentRepo,
    IncidentSort,
    IncidentSummary,
    NotFoundError,
    TraceItem,
)
from sentinel_brain.db.verification_repo import verification_out
from sentinel_brain.scribe.report import render_report

log = logging.getLogger(__name__)

DEFAULT_LIMIT: Final = 50
MAX_LIMIT: Final = 500
SORTS: Final[dict[str, IncidentSort]] = {"priority": "priority", "opened_at": "opened_at"}
MARKDOWN: Final = "text/markdown; charset=utf-8"
COMMENT_MAX: Final = 500

router = APIRouter(prefix="/api", tags=["incidents"], dependencies=[Depends(require_viewer)])

StateDep = Annotated[AppState, Depends(get_state)]
LimitQ = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
OffsetQ = Annotated[int, Query(ge=0)]
Comment = Annotated[str, StringConstraints(strip_whitespace=True, max_length=COMMENT_MAX)]


def utcnow() -> datetime:
    """Request clock (feedback `at`, report `generated_at`); tests monkeypatch it."""
    return datetime.now(UTC)


class IncidentList(BaseModel):
    items: list[IncidentSummary]
    total: int


class TraceList(BaseModel):
    items: list[TraceItem]
    total: int


class FeedbackRequest(BaseModel):
    rating: Literal["up", "down"]
    comment: Comment | None = None


class FeedbackOut(BaseModel):
    """Stored in `Incident.feedback` and returned as the incident detail `feedback`."""

    rating: Literal["up", "down"]
    comment: str | None
    by: str
    at: str


@contextmanager
def repo_errors(what: str) -> Iterator[None]:
    """Map repository failures to the error envelope: unknown id -> 404, database down -> 503."""
    try:
        yield
    except NotFoundError as exc:
        raise ApiError(404, "not_found", str(exc)) from exc
    except (SQLAlchemyError, OSError) as exc:
        log.warning("database error while reading %s: %s", what, type(exc).__name__)
        raise ApiError(
            503, "dependency_unavailable", "database is not reachable", {"component": "db"}
        ) from exc


def parse_states(raw: list[str] | None) -> list[str] | None:
    """`?state=OPEN,INVESTIGATING&state=VERIFYING` -> states (case-insensitive, de-duplicated);
    None when absent; ApiError 400 for an unknown state."""
    if not raw:
        return None
    wanted = list(dict.fromkeys(p.strip().upper() for r in raw for p in r.split(",") if p.strip()))
    if not wanted:
        return None
    unknown = [s for s in wanted if s not in INCIDENT_STATES]
    if unknown:
        raise ApiError(
            400,
            "bad_request",
            f"unknown state(s): {', '.join(unknown)}",
            {"unknown": unknown, "allowed": list(INCIDENT_STATES)},
        )
    return wanted


def parse_sort(raw: str) -> IncidentSort:
    sort = SORTS.get(raw.strip().lower())
    if sort is None:
        raise ApiError(
            400,
            "bad_request",
            f"unknown sort {raw!r}",
            {"sort": raw, "allowed": list(SORTS)},
        )
    return sort


@router.get("/incidents", response_model=IncidentList)
async def list_incidents(
    app_state: StateDep,
    state: Annotated[list[str] | None, Query()] = None,
    sort: str = "priority",
    limit: LimitQ = DEFAULT_LIMIT,
    offset: OffsetQ = 0,
) -> IncidentList:
    repo = require_repo(app_state)
    states = parse_states(state)
    order = parse_sort(sort)
    with repo_errors("incidents"):
        items, total = await repo.list_incidents(
            states=states, sort=order, limit=limit, offset=offset
        )
    return IncidentList(items=items, total=total)


async def build_detail(state: AppState, incident_id: int) -> IncidentDetail:
    """The full incident detail: the repo's view (summary, timeline, evidence, RCA, `kb_match`,
    `feedback`) plus plans/actions/approvals (Phase 5) and verifications (Phase 6), with the live
    progress of a running verification window overlaid. Call inside `repo_errors`."""
    repo = require_repo(state)
    detail = await repo.incident_detail(incident_id)
    plans, actions, approvals = await repo.remediation_rows(incident_id)
    verifications: list[dict[str, Any]] = []
    if state.verifications is not None:
        for row in await state.verifications.list_verifications(incident_id):
            progress = state.verification_progress.get(row.id) if row.outcome is None else None
            verifications.append(verification_out(row, progress))
    action_items = [action_out(a).model_dump(mode="json") for a in actions]
    return detail.model_copy(
        update={
            "plans": [plan_out(p) for p in plans],
            "actions": action_items,
            "approvals": [approval_out(a).model_dump(mode="json") for a in approvals],
            "verifications": verifications,
            "prediction": prediction_out(
                detail.anomalies, action_items, detail.state, utcnow(), detail.root_service
            ),
        }
    )


async def full_trace(repo: IncidentRepo, incident_id: int) -> list[dict[str, Any]]:
    """Every trace item of the incident, oldest first (all pages)."""
    items: list[dict[str, Any]] = []
    while True:
        page, total = await repo.list_trace(incident_id, limit=MAX_LIMIT, offset=len(items))
        items.extend(page)
        if not page or len(items) >= total:
            return items


@router.get("/incidents/{incident_id}", response_model=IncidentDetail)
async def get_incident(incident_id: str, app_state: StateDep) -> IncidentDetail:
    require_repo(app_state)
    n = parse_id(INCIDENT_PREFIX, incident_id)
    with repo_errors("incident"):
        return await build_detail(app_state, n)


@router.get(
    "/incidents/{incident_id}/report.md",
    response_class=Response,
    responses={200: {"content": {MARKDOWN: {}}}},
)
async def get_incident_report(incident_id: str, app_state: StateDep) -> Response:
    """The Scribe's Markdown report, as a download (`INC-0004.md`)."""
    repo = require_repo(app_state)
    n = parse_id(INCIDENT_PREFIX, incident_id)
    with repo_errors("incident report"):
        detail = await build_detail(app_state, n)
        trace = await full_trace(repo, n)
    text = render_report(
        detail,
        trace=trace,
        actions=detail.actions,
        plans=detail.plans,
        verifications=detail.verifications,
        kb_match=detail.kb_match,
        generated_at=utcnow(),
    )
    return Response(
        content=text,
        media_type=MARKDOWN,
        headers={"Content-Disposition": f'attachment; filename="{detail.id}.md"'},
    )


@router.post("/incidents/{incident_id}/feedback", response_model=FeedbackOut)
async def post_incident_feedback(
    incident_id: str, body: FeedbackRequest, app_state: StateDep, user: OperatorDep
) -> FeedbackOut:
    """Operator thumbs up/down on the RCA. Replaces any earlier feedback on the incident and
    counts the rating on the knowledge-base entry the incident resolved (if any)."""
    repo = require_repo(app_state)
    n = parse_id(INCIDENT_PREFIX, incident_id)
    now = utcnow()
    feedback = FeedbackOut(
        rating=body.rating, comment=body.comment or None, by=user.username, at=iso_z(now)
    )
    with repo_errors("incident feedback"):
        await repo.set_feedback(n, feedback.model_dump())
        if app_state.kb is not None:
            await app_state.kb.record_feedback(n, body.rating, now)
    await _audit_feedback(app_state, format_id(INCIDENT_PREFIX, n), feedback, now)
    return feedback


async def _audit_feedback(state: AppState, incident: str, fb: FeedbackOut, now: datetime) -> None:
    """Audit the rating when the wired audit log can also append (`AuditSink`); a failure is
    logged, never fatal: the feedback itself is already stored."""
    append = getattr(state.audit, "append", None)
    if not callable(append):
        return
    try:
        await append(
            f"user:{fb.by}",
            "incident.feedback",
            {"incident_id": incident, "rating": fb.rating, "comment": fb.comment},
            now,
        )
    except Exception:
        log.exception("could not audit feedback on %s", incident)


@router.get("/incidents/{incident_id}/trace", response_model=TraceList)
async def get_incident_trace(
    incident_id: str,
    app_state: StateDep,
    limit: LimitQ = DEFAULT_LIMIT,
    offset: OffsetQ = 0,
) -> TraceList:
    """The incident's agent steps, oldest first (`seq` ascending)."""
    repo = require_repo(app_state)
    n = parse_id(INCIDENT_PREFIX, incident_id)
    with repo_errors("incident trace"):
        items, total = await repo.list_trace(n, limit=limit, offset=offset)
    return TraceList(items=[TraceItem.model_validate(i) for i in items], total=total)
