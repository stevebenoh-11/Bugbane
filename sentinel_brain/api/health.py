"""GET /api/health: component status of the control plane (contract in docs/API.md)."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from sentinel_brain import __version__

OverallStatus = Literal["ok", "degraded", "down"]
ComponentStatus = Literal["ok", "degraded", "down", "disabled", "unknown"]


class HealthResponse(BaseModel):
    status: OverallStatus
    version: str
    components: dict[str, ComponentStatus]


router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def get_health() -> HealthResponse:
    # Phase 0 reports only the brain itself. db, executor, prometheus, collectors
    # and llm are added to `components` by the phases that introduce them.
    return HealthResponse(status="ok", version=__version__, components={"brain": "ok"})
