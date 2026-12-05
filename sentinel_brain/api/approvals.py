"""GET /api/approvals, GET /api/approvals/{id} (viewer) and POST /api/approvals/{id} (operator);
contract in docs/API.md "Approvals" (Phase 5)."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, StringConstraints

from sentinel_brain.api.auth import OperatorDep, require_viewer
from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.ids import parse_id
from sentinel_brain.api.incidents import DEFAULT_LIMIT, LimitQ, OffsetQ
from sentinel_brain.api.remediation_common import (
    APPROVAL_PREFIX,
    ApprovalOut,
    approval_out,
    require_remediation,
    require_store,
    store_errors,
)
from sentinel_brain.api.state import AppState, get_state
from sentinel_brain.policy.model import ApprovalConflict

router = APIRouter(prefix="/api", tags=["approvals"], dependencies=[Depends(require_viewer)])

StateDep = Annotated[AppState, Depends(get_state)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=500)]

CONFLICT_STATUS: dict[str, int] = {"already_decided": 409, "approval_expired": 410}


class ApprovalList(BaseModel):
    items: list[ApprovalOut]
    total: int


class DecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]
    reason: Reason


@router.get("/approvals", response_model=ApprovalList)
async def list_approvals(
    state: StateDep,
    pending: bool | None = None,
    limit: LimitQ = DEFAULT_LIMIT,
    offset: OffsetQ = 0,
) -> ApprovalList:
    """Newest first. `pending=true`: awaiting a decision; `pending=false`: decided or expired."""
    store = require_store(state)
    with store_errors("approvals"):
        rows, total = await store.list_approvals(pending=pending, limit=limit, offset=offset)
    return ApprovalList(items=[approval_out(r) for r in rows], total=total)


@router.get("/approvals/{approval_id}", response_model=ApprovalOut)
async def get_approval(approval_id: str, state: StateDep) -> ApprovalOut:
    store = require_store(state)
    pk = parse_id(APPROVAL_PREFIX, approval_id)
    with store_errors("approval"):
        row = await store.get_approval(pk)
    if row is None:
        raise ApiError(404, "not_found", f"unknown approval {approval_id!r}", {"id": approval_id})
    return approval_out(row)


@router.post("/approvals/{approval_id}", response_model=ApprovalOut)
async def decide_approval(
    approval_id: str, body: DecisionRequest, state: StateDep, user: OperatorDep
) -> ApprovalOut:
    """Approve or reject a pending approval. 409 `already_decided`, 410 `approval_expired`."""
    remediation = require_remediation(state)
    pk = parse_id(APPROVAL_PREFIX, approval_id)
    try:
        with store_errors("approval"):
            row = await remediation.decide(pk, body.decision, body.reason, user.username)
    except ApprovalConflict as exc:
        raise ApiError(
            CONFLICT_STATUS.get(exc.code, 409), exc.code, str(exc), {"id": approval_id}
        ) from exc
    return approval_out(row)
