"""Runtime settings; contract in docs/API.md "Settings".

  GET /api/settings/autonomy (viewer), PUT /api/settings/autonomy (admin)   Phase 5
  GET /api/settings/llm (viewer),      PUT /api/settings/llm (admin)        Phase 11, D-075

The LLM toggle swaps the gateway's provider in place (`default` = back to `LLM_PROVIDER`, `none` =
no LLM, `broken` = simulated outage). It is audited (`settings.llm`) before it takes effect, shows
in GET /api/health (`components.llm`, `degraded_mode`) at once, and is not persisted: a brain
restart goes back to the configured provider.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from sentinel_brain.api.auth import AdminDep, require_viewer
from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.remediation_common import (
    AutonomyOut,
    autonomy_out,
    require_remediation,
    store_errors,
)
from sentinel_brain.api.state import AppState, get_state
from sentinel_brain.llm.client import LLMChoice, LLMClient
from sentinel_brain.llm.gateway import GatewayStatus

log = logging.getLogger(__name__)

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


# ---- LLM provider toggle (Phase 11) ------------------------------------------------------------


class LLMSettingOut(BaseModel):
    provider: str  # active: anthropic | ollama | mock | broken | none
    configured: str  # LLM_PROVIDER
    status: GatewayStatus  # ok | disabled | degraded | down
    degraded_reason: str | None = None  # disabled | simulated_outage | circuit_open | ...


class LLMRequest(BaseModel):
    provider: LLMChoice


def llm_gateway(request: Request) -> LLMClient:
    """The process's LLM gateway (`app.state.runtime.gateway`, built at startup), or 503."""
    gateway = getattr(getattr(request.app.state, "runtime", None), "gateway", None)
    if not isinstance(gateway, LLMClient):
        raise ApiError(
            503, "dependency_unavailable", "the LLM gateway is not available", {"component": "llm"}
        )
    return gateway


GatewayDep = Annotated[LLMClient, Depends(llm_gateway)]


def llm_out(gateway: LLMClient) -> LLMSettingOut:
    return LLMSettingOut(
        provider=gateway.active,
        configured=gateway.configured,
        status=gateway.status,
        degraded_reason=gateway.degraded_reason,
    )


def _target(gateway: LLMClient, choice: LLMChoice) -> str:
    if choice == "default":
        return gateway.configured
    return choice


@router.get("/llm", response_model=LLMSettingOut)
async def get_llm(gateway: GatewayDep) -> LLMSettingOut:
    return llm_out(gateway)


@router.put("/llm", response_model=LLMSettingOut)
async def put_llm(
    body: LLMRequest, state: StateDep, gateway: GatewayDep, user: AdminDep
) -> LLMSettingOut:
    """Switch the LLM provider at runtime: `default` | `none` | `broken` (simulated outage).
    Audited first: when the audit chain cannot record it, nothing changes (503)."""
    payload = {
        "from": gateway.active,
        "to": _target(gateway, body.provider),
        "choice": body.provider,
        "configured": gateway.configured,
    }
    append: Any = getattr(state.audit, "append", None)
    if callable(append):
        try:
            await append(f"user:{user.username}", "settings.llm", payload)
        except Exception as exc:
            log.exception("audit append for settings.llm failed")
            raise ApiError(
                503,
                "dependency_unavailable",
                "the audit log is not available; the LLM provider was not changed",
                {"component": "db"},
            ) from exc
    else:
        log.warning("no audit sink: settings.llm change by %s is not audited", user.username)
    gateway.use(body.provider)
    log.info(
        "LLM provider %s -> %s by %s (status %s)",
        payload["from"],
        gateway.active,
        user.username,
        gateway.status,
    )
    return llm_out(gateway)
