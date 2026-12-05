"""POST /api/deploy (operator): an operator-originated deploy through a signed executor ticket;
contract in docs/API.md "Deploy and chaos" (Phase 5). Never available to the planner/LLM."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, StringConstraints

from sentinel_brain.api.auth import OperatorDep
from sentinel_brain.api.remediation_common import (
    DeploymentOut,
    deployment_out,
    executor_error,
    policy_denied_error,
    require_remediation,
    store_errors,
)
from sentinel_brain.api.state import AppState, get_state
from sentinel_brain.policy.model import ExecutorError, PolicyDenied

router = APIRouter(prefix="/api", tags=["deploy"])

StateDep = Annotated[AppState, Depends(get_state)]
# Shape checks only; the policy engine decides whether the service/version may be deployed.
ServiceName = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")
]
Version = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
]


class DeployRequest(BaseModel):
    service: ServiceName
    version: Version


class DeployResponse(BaseModel):
    deployment: DeploymentOut


@router.post("/deploy", status_code=202, response_model=DeployResponse)
async def deploy(body: DeployRequest, state: StateDep, user: OperatorDep) -> DeployResponse:
    remediation = require_remediation(state)
    try:
        with store_errors("deploy"):
            record = await remediation.deploy(body.service, body.version, user.username)
    except PolicyDenied as exc:
        raise policy_denied_error(exc) from exc
    except ExecutorError as exc:
        raise executor_error(exc) from exc
    return DeployResponse(deployment=deployment_out(record))
