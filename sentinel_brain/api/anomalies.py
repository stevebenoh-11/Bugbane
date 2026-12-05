"""GET /api/anomalies (contract in docs/API.md, Phase 3)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from sentinel_brain.api.auth import require_viewer
from sentinel_brain.api.incidents import DEFAULT_LIMIT, LimitQ, OffsetQ, repo_errors
from sentinel_brain.api.state import AppState, get_state, require_repo
from sentinel_brain.db.incident_repo import AnomalyOut

router = APIRouter(prefix="/api", tags=["anomalies"], dependencies=[Depends(require_viewer)])


class AnomalyList(BaseModel):
    items: list[AnomalyOut]
    total: int


@router.get("/anomalies", response_model=AnomalyList)
async def list_anomalies(
    app_state: Annotated[AppState, Depends(get_state)],
    open_: Annotated[bool | None, Query(alias="open")] = None,
    service: str | None = None,
    limit: LimitQ = DEFAULT_LIMIT,
    offset: OffsetQ = 0,
) -> AnomalyList:
    """Newest first. `open=true`: still open; `open=false`: closed; absent: all."""
    repo = require_repo(app_state)
    with repo_errors("anomalies"):
        items, total = await repo.list_anomalies(
            open_only=open_, service=service or None, limit=limit, offset=offset
        )
    return AnomalyList(items=items, total=total)
