"""GET /api/incidents, GET /api/incidents/{id} (Phase 3) and GET /api/incidents/{id}/trace
(Phase 4); contract in docs/API.md."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from sentinel_brain.agents.state_machine import INCIDENT_STATES
from sentinel_brain.api.auth import require_viewer
from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.ids import parse_id
from sentinel_brain.api.state import AppState, get_state, require_repo
from sentinel_brain.db.incident_repo import (
    INCIDENT_PREFIX,
    IncidentDetail,
    IncidentSort,
    IncidentSummary,
    NotFoundError,
    TraceItem,
)

log = logging.getLogger(__name__)

DEFAULT_LIMIT: Final = 50
MAX_LIMIT: Final = 500
SORTS: Final[dict[str, IncidentSort]] = {"priority": "priority", "opened_at": "opened_at"}

router = APIRouter(prefix="/api", tags=["incidents"], dependencies=[Depends(require_viewer)])

StateDep = Annotated[AppState, Depends(get_state)]
LimitQ = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
OffsetQ = Annotated[int, Query(ge=0)]


class IncidentList(BaseModel):
    items: list[IncidentSummary]
    total: int


class TraceList(BaseModel):
    items: list[TraceItem]
    total: int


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


@router.get("/incidents/{incident_id}", response_model=IncidentDetail)
async def get_incident(incident_id: str, app_state: StateDep) -> IncidentDetail:
    repo = require_repo(app_state)
    n = parse_id(INCIDENT_PREFIX, incident_id)
    with repo_errors("incident"):
        return await repo.incident_detail(n)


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
