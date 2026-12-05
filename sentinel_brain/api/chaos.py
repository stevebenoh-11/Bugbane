"""POST /api/chaos/{scenario} and POST /api/chaos/reset (operator): the Chaos Lab; contract in
docs/API.md "Deploy and chaos" (Phase 7).

Faults and load profiles go over HTTP to ShopLite's token-guarded `/chaos/*` endpoints and the
load generator (`sentinel_brain.chaos`); the bad deploys S3/S8 go through the operator deploy path
(`RemediationService.deploy`, a signed executor ticket), like `POST /api/deploy`.

Errors: 403 `chaos_disabled` (CHAOS_ENABLED=false, production mode, or chaos off on the target
service), 404 unknown scenario, 422 bad params, 403 `policy_denied` (deploy), 409 `conflict`
(upstream refused in the current state), 503 `dependency_unavailable` (shop/loadgen unreachable,
token rejected, executor or remediation down). Every call is written to the audit log
(`chaos.injected`, `chaos.failed`, `chaos.reset`) when an audit sink is wired.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal, cast

from fastapi import APIRouter, Body, Depends, Path, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from sentinel_brain.api.auth import OperatorDep
from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.remediation_common import executor_error, policy_denied_error
from sentinel_brain.api.state import AppState, get_state
from sentinel_brain.chaos.client import ChaosUpstreamError
from sentinel_brain.chaos.config import ChaosConfig, ChaosConfigError
from sentinel_brain.chaos.lab import (
    ChaosDependencyError,
    ChaosLab,
    ChaosStepError,
    Deployer,
    redact_for_audit,
)
from sentinel_brain.chaos.scenarios import DEPLOY_SERVICE, SCENARIOS, get_scenario
from sentinel_brain.policy.model import AuditSink, DeploymentRecord, ExecutorError, PolicyDenied

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chaos", tags=["chaos"])

StateDep = Annotated[AppState, Depends(get_state)]
LAB_ATTR: Final = "chaos_lab"  # app.state attribute holding the process-wide ChaosLab


def get_lab(request: Request, state: StateDep) -> ChaosLab:
    """The app's ChaosLab: `app.state.chaos_lab` when wired at startup (or by tests), else built
    once from the environment and cached there."""
    lab = getattr(request.app.state, LAB_ATTR, None)
    if isinstance(lab, ChaosLab):
        return lab
    try:
        config = ChaosConfig.from_env(sentinel_env=state.settings.sentinel_env)
    except (ChaosConfigError, ValueError) as exc:
        raise ApiError(
            503, "dependency_unavailable", f"chaos configuration: {exc}", {"component": "chaos"}
        ) from exc
    lab = ChaosLab(config)
    setattr(request.app.state, LAB_ATTR, lab)
    return lab


LabDep = Annotated[ChaosLab, Depends(get_lab)]


class ChaosRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    params: dict[str, Any] = Field(default_factory=dict)


class InjectedOut(BaseModel):
    service: str
    endpoint: str
    params: dict[str, Any]


class ChaosRunOut(BaseModel):
    scenario: str
    description: str
    started_at: str
    injected: list[InjectedOut]


class ResetStepOut(BaseModel):
    target: str
    endpoint: str
    status: Literal["ok", "skipped", "unreachable", "error"]
    detail: str | None


class ResetOut(BaseModel):
    reset_at: str
    complete: bool
    steps: list[ResetStepOut]


# ---- helpers -------------------------------------------------------------------------------------


def require_active(lab: ChaosLab) -> None:
    reason = lab.config.disabled_reason
    if reason == "production":
        raise ApiError(
            403,
            "chaos_disabled",
            "the Chaos Lab is disabled in production mode",
            {"reason": "production"},
        )
    if reason == "flag":
        raise ApiError(
            403,
            "chaos_disabled",
            "the Chaos Lab is disabled (CHAOS_ENABLED=false)",
            {"reason": "disabled"},
        )


def deployer_for(state: AppState) -> Deployer | None:
    """The operator deploy path, or None while remediation is not wired."""
    remediation = state.remediation
    if remediation is None:
        return None

    async def deploy(
        service: str, version: str, user: str, deployed_at: datetime | None
    ) -> DeploymentRecord:
        if deployed_at is None:
            return await remediation.deploy(service, version, user)
        # S8 (D-005, D-052): `deployed_at` backdates the deployment record and the container's
        # `sentinel.deployed_at` label; optional keyword of RemediationService.deploy.
        return await remediation.deploy(service, version, user, deployed_at=deployed_at)

    return deploy


async def running_version(state: AppState, service: str) -> str | None:
    """The service's running version: live Docker telemetry first, else the active deployment."""
    snap = state.store.latest(service)
    if snap is not None and snap.version:
        return snap.version
    if state.remediation_store is None:
        return None
    try:
        rows = await state.remediation_store.deployments(service)
    except (SQLAlchemyError, OSError) as exc:
        log.warning("chaos reset: deployments unavailable: %s", type(exc).__name__)
        return None
    active = next((d for d in rows if d.status == "active"), None)
    return active.version if active is not None else None


async def audit(
    state: AppState, user: str, event: str, payload: Mapping[str, Any], ts: datetime
) -> None:
    """Append to the audit chain when the wired reader is also a sink (HashChainAuditLog is).
    Never fails the request."""
    sink = state.audit
    if sink is None or not callable(getattr(sink, "append", None)):
        return
    try:
        await cast(AuditSink, sink).append(f"user:{user}", event, payload, ts)
    except Exception as exc:  # the chaos call already happened; do not turn it into a 500
        log.warning("chaos: audit append %s failed: %s", event, type(exc).__name__)


def _validation_error(exc: ValidationError) -> ApiError:
    errors = [
        {
            "loc": [
                "body",
                "params",
                *(p if isinstance(p, int | str) else str(p) for p in e["loc"]),
            ],
            "msg": str(e.get("msg", "")),
            "type": str(e.get("type", "")),
        }
        for e in exc.errors()
    ]
    return ApiError(422, "validation_error", "invalid scenario params", {"errors": errors})


def _upstream_error(exc: ChaosUpstreamError) -> ApiError:
    details: dict[str, Any] = {
        "component": exc.target,
        "endpoint": exc.endpoint,
        "status_code": exc.status_code,
    }
    status = exc.status_code
    if status == 404:
        return ApiError(
            403,
            "chaos_disabled",
            f"chaos endpoints are disabled on {exc.target} (CHAOS_ENABLED=false there)",
            details,
        )
    if status == 409:
        return ApiError(409, "conflict", exc.message, details)
    if status == 422:
        return ApiError(422, "validation_error", exc.message, {**details, "errors": []})
    if status in (401, 403):
        return ApiError(
            503,
            "dependency_unavailable",
            f"{exc.target} rejected the chaos token (CHAOS_TOKEN mismatch)",
            details,
        )
    return ApiError(503, "dependency_unavailable", exc.message, details)


def step_error(exc: Exception) -> ApiError | None:
    """The documented error for a failed step, or None for an unexpected one (500)."""
    if isinstance(exc, ChaosUpstreamError):
        return _upstream_error(exc)
    if isinstance(exc, PolicyDenied):
        return policy_denied_error(exc)
    if isinstance(exc, ExecutorError):
        return executor_error(exc)
    if isinstance(exc, ChaosDependencyError):
        return ApiError(503, "dependency_unavailable", str(exc), {"component": exc.component})
    if isinstance(exc, SQLAlchemyError | OSError):
        return ApiError(
            503, "dependency_unavailable", "database is not reachable", {"component": "db"}
        )
    return None


def _now() -> datetime:
    return datetime.now(UTC)


# ---- routes (reset first: "/reset" must not match "/{scenario}") --------------------------------


@router.post("/reset", response_model=ResetOut)
async def reset(state: StateDep, user: OperatorDep, lab: LabDep) -> ResetOut:
    """Clear every fault, baseline traffic, payments back to v1 (best effort, per-step report).
    A crashed service stays `unreachable` here until Sentinel (or `make reset`) restarts it."""
    require_active(lab)
    report = await lab.reset(
        user=user.username,
        deployer=deployer_for(state),
        payments_version=await running_version(state, DEPLOY_SERVICE),
    )
    body = report.as_json()
    await audit(state, user.username, "chaos.reset", body, report.reset_at)
    if report.all_unreachable:
        raise ApiError(
            503,
            "dependency_unavailable",
            "no ShopLite service or the load generator is reachable from the brain",
            {"component": "shopnet", "steps": body["steps"]},
        )
    return ResetOut.model_validate(body)


@router.post("/{scenario}", status_code=202, response_model=ChaosRunOut)
async def inject(
    scenario: Annotated[str, Path(max_length=16)],
    state: StateDep,
    user: OperatorDep,
    lab: LabDep,
    body: Annotated[ChaosRequest | None, Body()] = None,
) -> ChaosRunOut:
    require_active(lab)
    spec = get_scenario(scenario)
    if spec is None:
        raise ApiError(
            404,
            "not_found",
            f"unknown scenario {scenario!r}",
            {"scenario": scenario, "known": sorted(SCENARIOS)},
        )
    params = body.params if body is not None else {}
    try:
        run = await lab.run(spec, params, user=user.username, deployer=deployer_for(state))
    except ValidationError as exc:
        raise _validation_error(exc) from exc
    except ChaosDependencyError as exc:
        raise ApiError(
            503, "dependency_unavailable", str(exc), {"component": exc.component}
        ) from exc
    except ChaosStepError as exc:
        mapped = step_error(exc.cause)
        await audit(
            state,
            user.username,
            "chaos.failed",
            {
                "scenario": spec.id,
                "error": mapped.code if mapped is not None else "internal_error",
                "message": str(exc)[:300],
                "injected": redact_for_audit(exc.injected),
            },
            _now(),
        )
        if mapped is None:
            raise
        mapped.details["injected"] = exc.injected
        raise mapped from exc.cause
    payload = run.as_json()
    await audit(
        state,
        user.username,
        "chaos.injected",
        {**payload, "injected": redact_for_audit(run.injected)},
        run.started_at,
    )
    return ChaosRunOut.model_validate(payload)
