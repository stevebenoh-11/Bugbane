"""POST /api/incidents/{id}/ask (viewer, Phase 9, D-067): "Ask Sentinel", a read-only question
about one incident, answered from its evidence only (see agents/ask.py). Never acts, never stores
the answer; the LLM call (if any) is recorded in `llm_calls` and counted on the incident's cost.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, StringConstraints

from sentinel_brain.agents.ask import QUESTION_MAX, QUESTION_MIN, answer_question
from sentinel_brain.api.auth import ViewerDep, require_viewer
from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.ids import parse_id
from sentinel_brain.api.incidents import build_detail, repo_errors
from sentinel_brain.api.state import AppState, get_state, require_repo
from sentinel_brain.db.incident_repo import INCIDENT_PREFIX

ASK_PER_MINUTE: Final = 10  # per user: each question may cost an LLM call
LIMITER_ATTR: Final = "ask_limiter"

router = APIRouter(prefix="/api", tags=["ask"], dependencies=[Depends(require_viewer)])
StateDep = Annotated[AppState, Depends(get_state)]
Question = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=QUESTION_MIN, max_length=QUESTION_MAX),
]


class AskRequest(BaseModel):
    question: Question


class CitationOut(BaseModel):
    id: str
    kind: str
    summary: str
    quarantined: bool


class AskOut(BaseModel):
    incident_id: str
    question: str
    answer: str
    citations: list[CitationOut]
    grounded: bool  # at least one cited evidence id exists on the incident
    answerable: bool
    mode: str  # llm | fallback
    degraded: bool
    reason: str | None
    model: str | None
    tokens: int
    cost_usd: float


class AskLimiter:
    """At most `per_minute` questions per user in any 60 s window (process-local)."""

    def __init__(self, per_minute: int = ASK_PER_MINUTE) -> None:
        self.per_minute = per_minute
        self._hits: dict[str, deque[float]] = {}

    def allow(self, user: str, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        hits = self._hits.setdefault(user, deque())
        while hits and t - hits[0] >= 60.0:
            hits.popleft()
        if len(hits) >= self.per_minute:
            return False
        hits.append(t)
        return True


def _limiter(request: Request) -> AskLimiter:
    limiter = getattr(request.app.state, LIMITER_ATTR, None)
    if not isinstance(limiter, AskLimiter):
        limiter = AskLimiter()
        setattr(request.app.state, LIMITER_ATTR, limiter)
    return limiter


def _gateway(request: Request) -> Any:
    """The live LLM gateway (`app.state.runtime.gateway`), read per request (it can be swapped
    at runtime); None when the LLM layer is not started."""
    return getattr(getattr(request.app.state, "runtime", None), "gateway", None)


@router.post("/incidents/{incident_id}/ask", response_model=AskOut)
async def ask_incident(
    incident_id: str, body: AskRequest, request: Request, app_state: StateDep, user: ViewerDep
) -> AskOut:
    require_repo(app_state)
    n = parse_id(INCIDENT_PREFIX, incident_id)
    if not _limiter(request).allow(user.username):
        raise ApiError(
            429,
            "rate_limited",
            f"at most {ASK_PER_MINUTE} questions per minute",
            {"per_minute": ASK_PER_MINUTE},
        )
    with repo_errors("incident"):
        detail = await build_detail(app_state, n)
    result = await answer_question(_gateway(request), detail, n, body.question)
    return AskOut(
        incident_id=detail.id,
        question=body.question,
        answer=result.answer,
        citations=[
            CitationOut(id=c.id, kind=c.kind, summary=c.summary, quarantined=c.quarantined)
            for c in result.citations
        ],
        grounded=bool(result.citations),
        answerable=result.answerable,
        mode=result.mode,
        degraded=result.degraded,
        reason=result.reason,
        model=result.model,
        tokens=result.tokens,
        cost_usd=result.cost_usd,
    )
