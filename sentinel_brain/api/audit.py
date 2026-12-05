"""GET /api/audit and GET /api/audit/verify (viewer): the hash-chained audit log; contract in
docs/API.md "Audit" (Phase 5)."""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from sentinel_brain.api.auth import require_viewer
from sentinel_brain.api.incidents import MAX_LIMIT
from sentinel_brain.api.remediation_common import (
    AuditEntryOut,
    AuditVerifyOut,
    audit_entry_out,
    audit_verify_out,
    require_audit,
    store_errors,
)
from sentinel_brain.api.state import AppState, get_state

DEFAULT_AUDIT_LIMIT: Final = 100

router = APIRouter(prefix="/api/audit", tags=["audit"], dependencies=[Depends(require_viewer)])

StateDep = Annotated[AppState, Depends(get_state)]


class AuditList(BaseModel):
    items: list[AuditEntryOut]
    total: int


@router.get("", response_model=AuditList)
async def list_audit(
    state: StateDep,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_AUDIT_LIMIT,
    after_seq: Annotated[int, Query(ge=0)] = 0,
) -> AuditList:
    """Entries with seq > after_seq, oldest first; `total` counts every entry."""
    audit = require_audit(state)
    with store_errors("audit log"):
        entries, total = await audit.list(limit=limit, after_seq=after_seq)
    return AuditList(items=[audit_entry_out(e) for e in entries], total=total)


@router.get("/verify", response_model=AuditVerifyOut)
async def verify_audit(state: StateDep) -> AuditVerifyOut:
    audit = require_audit(state)
    with store_errors("audit log"):
        return audit_verify_out(await audit.verify())
