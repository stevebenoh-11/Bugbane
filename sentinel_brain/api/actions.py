"""GET /api/actions (viewer) and POST /api/actions/{id}/undo (operator, Phase 6); contract in
docs/API.md "Actions (ledger)"."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from sentinel_brain.api.auth import OperatorDep, require_viewer
from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.ids import parse_id
from sentinel_brain.api.incidents import DEFAULT_LIMIT, LimitQ, OffsetQ
from sentinel_brain.api.remediation_common import (
    INCIDENT_PREFIX,
    ActionOut,
    action_out,
    require_store,
    store_errors,
)
from sentinel_brain.api.state import AppState, get_state
from sentinel_brain.db.models import ACTION_STATES

router = APIRouter(prefix="/api", tags=["actions"], dependencies=[Depends(require_viewer)])

StateDep = Annotated[AppState, Depends(get_state)]


class ActionList(BaseModel):
    items: list[ActionOut]
    total: int


def _incident_filter(raw: str | None) -> int | None:
    if raw is None or not raw.strip():
        return None
    try:
        return parse_id(INCIDENT_PREFIX, raw)
    except ApiError as exc:
        raise ApiError(
            400, "bad_request", f"incident_id must look like INC-0001, got {raw!r}"
        ) from exc


def _state_filter(raw: str | None) -> str | None:
    if raw is None or not raw.strip():
        return None
    value = raw.strip().lower()
    if value not in ACTION_STATES:
        raise ApiError(
            400,
            "bad_request",
            f"unknown action state {raw!r}",
            {"state": raw, "allowed": list(ACTION_STATES)},
        )
    return value


@router.get("/actions", response_model=ActionList)
async def list_actions(
    app_state: StateDep,
    incident_id: str | None = None,
    state: str | None = None,
    limit: LimitQ = DEFAULT_LIMIT,
    offset: OffsetQ = 0,
) -> ActionList:
    """Ledger rows, newest first; `?incident_id=INC-0005&state=succeeded` filter."""
    store = require_store(app_state)
    incident = _incident_filter(incident_id)
    wanted = _state_filter(state)
    with store_errors("actions"):
        rows, total = await store.list_actions(
            incident_id=incident, state=wanted, limit=limit, offset=offset
        )
    return ActionList(items=[action_out(r) for r in rows], total=total)


@router.post("/actions/{action_id}/undo", status_code=202, response_model=ActionOut)
async def undo_action(action_id: str, _: OperatorDep) -> ActionOut:
    """Arrives in Phase 6 (inverse catalog action through the policy engine)."""
    raise ApiError(
        501,
        "not_implemented",
        "undo arrives in Phase 6",
        {"id": action_id, "phase": 6},
    )
