"""GET /api/settings/autonomy (viewer) and PUT /api/settings/autonomy (admin); contract in
docs/API.md "Settings" (Phase 5)."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from sentinel_brain.api.auth import AdminDep, require_viewer
from sentinel_brain.api.remediation_common import (
    AutonomyOut,
    autonomy_out,
    require_remediation,
    store_errors,
)
from sentinel_brain.api.state import AppState, get_state

router = APIRouter(
    prefix="/api/settings", tags=["settings"], dependencies=[Depends(require_viewer)]
)

StateDep = Annotated[AppState, Depends(get_state)]


class AutonomyRequest(BaseModel):
    mode: Literal["off", "suggest", "auto"]


@router.get("/autonomy", response_model=AutonomyOut)
async def get_autonomy(state: StateDep) -> AutonomyOut:
    remediation = require_remediation(state)
    with store_errors("autonomy setting"):
        return autonomy_out(await remediation.autonomy())


@router.put("/autonomy", response_model=AutonomyOut)
async def put_autonomy(body: AutonomyRequest, state: StateDep, user: AdminDep) -> AutonomyOut:
    """`off` = recommend only, `suggest` = everything needs approval, `auto` = tiers apply."""
    remediation = require_remediation(state)
    with store_errors("autonomy setting"):
        return autonomy_out(await remediation.set_autonomy(body.mode, user.username))
