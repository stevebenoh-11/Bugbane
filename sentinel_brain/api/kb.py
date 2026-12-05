"""GET /api/kb (viewer, Phase 6): the knowledge base of past failure modes and what resolved them;
contract in docs/API.md "Knowledge base"."""

from __future__ import annotations

from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from sentinel_brain.api.auth import require_viewer
from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.incidents import DEFAULT_LIMIT, OffsetQ, repo_errors
from sentinel_brain.api.state import AppState, get_state
from sentinel_brain.kb.model import KnowledgeBase
from sentinel_brain.kb.repo import kb_entry_out

KB_MAX_LIMIT: Final = 200

router = APIRouter(prefix="/api", tags=["kb"], dependencies=[Depends(require_viewer)])

StateDep = Annotated[AppState, Depends(get_state)]
KBLimitQ = Annotated[int, Query(ge=1, le=KB_MAX_LIMIT)]


class KBList(BaseModel):
    items: list[dict[str, Any]]
    total: int


def require_kb(state: AppState) -> KnowledgeBase:
    if state.kb is None:
        raise ApiError(
            503,
            "dependency_unavailable",
            "the knowledge base is not available",
            {"component": "kb"},
        )
    return state.kb


@router.get("/kb", response_model=KBList)
async def list_kb(state: StateDep, limit: KBLimitQ = DEFAULT_LIMIT, offset: OffsetQ = 0) -> KBList:
    """Entries, most recently updated first."""
    kb = require_kb(state)
    with repo_errors("knowledge base"):
        entries, total = await kb.list(limit=limit, offset=offset)
    return KBList(items=[kb_entry_out(e) for e in entries], total=total)
