"""Shared pieces of the Phase 5 routers (approvals, actions, settings, deploy, audit): the
dependency guards (503 while a component is not wired), error mapping and the API objects of
docs/API.md built from the `policy.model` rows."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Final, Literal

from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.ids import format_id
from sentinel_brain.api.state import AppState, iso_z
from sentinel_brain.audit.log import format_ts
from sentinel_brain.policy.model import (
    ActionRow,
    ApprovalRow,
    AuditEntry,
    AuditReader,
    AuditVerification,
    AutonomySetting,
    DeploymentRecord,
    ExecutorError,
    PlanRow,
    PolicyDenied,
    RemediationService,
    RemediationStore,
)

log = logging.getLogger(__name__)

ACTION_PREFIX: Final = "ACT"
APPROVAL_PREFIX: Final = "APR"
PLAN_PREFIX: Final = "PLAN"
DEPLOYMENT_PREFIX: Final = "DEP"
INCIDENT_PREFIX: Final = "INC"
HYPOTHESIS_PREFIX: Final = "HYP"


# ---- guards -------------------------------------------------------------------------------------


def _unavailable(component: str, what: str) -> ApiError:
    return ApiError(
        503, "dependency_unavailable", f"{what} is not available", {"component": component}
    )


def require_remediation(state: AppState) -> RemediationService:
    if state.remediation is None:
        raise _unavailable("remediation", "remediation")
    return state.remediation


def require_store(state: AppState) -> RemediationStore:
    if state.remediation_store is None:
        raise _unavailable("db", "the remediation store")
    return state.remediation_store


def require_audit(state: AppState) -> AuditReader:
    if state.audit is None:
        raise _unavailable("audit", "the audit log")
    return state.audit


def policy_denied_error(exc: PolicyDenied) -> ApiError:
    """403 `policy_denied` with the engine's reasons (deploy, undo)."""
    d = exc.decision
    return ApiError(
        403,
        "policy_denied",
        str(exc),
        {"reasons": list(d.reasons), "action_id": d.action_id, "tier": d.tier},
    )


def executor_error(exc: ExecutorError) -> ApiError:
    """503 `dependency_unavailable` for an executor refusal or outage (deploy, undo)."""
    return ApiError(
        503,
        "dependency_unavailable",
        f"executor refused or unreachable: {exc}",
        {"component": "executor", "code": exc.code, "status_code": exc.status_code},
    )


@contextmanager
def store_errors(what: str) -> Iterator[None]:
    """Unknown id -> 404, database unreachable -> 503."""
    try:
        yield
    except LookupError as exc:
        raise ApiError(404, "not_found", str(exc) or f"{what} not found") from exc
    except (SQLAlchemyError, OSError) as exc:
        log.warning("database error while handling %s: %s", what, type(exc).__name__)
        raise ApiError(
            503, "dependency_unavailable", "database is not reachable", {"component": "db"}
        ) from exc


def _opt_id(prefix: str, n: int | None) -> str | None:
    return format_id(prefix, n) if n is not None else None


# ---- API objects (docs/API.md) ------------------------------------------------------------------


class ApprovalOut(BaseModel):
    id: str
    incident_id: str
    action_id: str
    status: Literal["pending", "approved", "rejected", "expired"]
    requested_at: str
    expires_at: str
    card: dict[str, Any]
    decided_by: str | None
    decision: Literal["approve", "reject"] | None
    reason: str | None
    decided_at: str | None


def approval_out(row: ApprovalRow) -> ApprovalOut:
    return ApprovalOut(
        id=format_id(APPROVAL_PREFIX, row.id),
        incident_id=format_id(INCIDENT_PREFIX, row.incident_id),
        action_id=format_id(ACTION_PREFIX, row.action_pk),
        status=row.status,
        requested_at=iso_z(row.requested_at),
        expires_at=iso_z(row.expires_at),
        card=dict(row.card),
        decided_by=row.decided_by,
        decision=row.decision,
        reason=row.reason,
        decided_at=iso_z(row.decided_at) if row.decided_at else None,
    )


class ActionOut(BaseModel):
    id: str
    incident_id: str | None
    plan_id: str | None
    action_id: str
    params: dict[str, Any]
    risk_tier: Literal["T0", "T1", "T2", "T3"] | None
    ticket_id: str | None
    idempotency_key: str
    state: Literal["pending", "approved", "executing", "succeeded", "failed", "undone", "denied"]
    origin: Literal["planner", "operator"]
    started_at: str | None
    finished_at: str | None
    result: dict[str, Any] | None
    undo_of: str | None


def action_out(row: ActionRow) -> ActionOut:
    return ActionOut(
        id=format_id(ACTION_PREFIX, row.id),
        incident_id=_opt_id(INCIDENT_PREFIX, row.incident_id),
        plan_id=_opt_id(PLAN_PREFIX, row.plan_id),
        action_id=row.action_id,
        params=dict(row.params),
        risk_tier=row.risk_tier,
        ticket_id=row.ticket_id,
        idempotency_key=row.idempotency_key,
        state=row.state,
        origin=row.origin,
        started_at=iso_z(row.started_at) if row.started_at else None,
        finished_at=iso_z(row.finished_at) if row.finished_at else None,
        result=dict(row.result) if row.result is not None else None,
        undo_of=_opt_id(ACTION_PREFIX, row.undo_of),
    )


def _plan_step_out(step: Mapping[str, Any]) -> dict[str, Any]:
    params = step.get("params")
    return {
        "action_id": step.get("action_id"),
        "params": dict(params) if isinstance(params, Mapping) else {},
        # stored as `reason` by the planner; docs/API.md calls it `rationale`
        "rationale": step.get("rationale", step.get("reason")),
        "tier": step.get("tier"),
    }


def plan_out(row: PlanRow) -> dict[str, Any]:
    """Incident detail `plans` item (docs/API.md)."""
    return {
        "id": format_id(PLAN_PREFIX, row.id),
        "hypothesis_id": _opt_id(HYPOTHESIS_PREFIX, row.hypothesis_id),
        "steps": [_plan_step_out(s) for s in row.steps],
        "risk_tier": row.risk_tier,
        "policy_decision": row.policy_decision,
        "policy_reasons": list(row.policy_reasons),
        "success_criteria": [dict(c) for c in row.success_criteria],
        "simulation": dict(row.simulation) if row.simulation is not None else None,
        "created_at": iso_z(row.created_at),
    }


class AutonomyOut(BaseModel):
    mode: Literal["off", "suggest", "auto"]
    updated_by: str
    updated_at: str


def autonomy_out(setting: AutonomySetting) -> AutonomyOut:
    return AutonomyOut(
        mode=setting.mode, updated_by=setting.updated_by, updated_at=iso_z(setting.updated_at)
    )


class DeploymentOut(BaseModel):
    id: str
    service: str
    version: str
    image: str
    deployed_at: str
    status: Literal["active", "rolled_back"]
    known_good: bool


def deployment_out(rec: DeploymentRecord) -> DeploymentOut:
    return DeploymentOut(
        id=format_id(DEPLOYMENT_PREFIX, rec.id),
        service=rec.service,
        version=rec.version,
        image=rec.image,
        deployed_at=iso_z(rec.deployed_at),
        status=rec.status,
        known_good=rec.known_good,
    )


class AuditEntryOut(BaseModel):
    seq: int
    ts: str
    actor: str
    event: str
    payload: dict[str, Any]
    prev_hash: str
    hash: str


def audit_entry_out(entry: AuditEntry) -> AuditEntryOut:
    return AuditEntryOut(
        seq=entry.seq,
        # The exact hashed form (microseconds), so clients can recompute the chain.
        ts=format_ts(entry.ts),
        actor=entry.actor,
        event=entry.event,
        payload=dict(entry.payload),
        prev_hash=entry.prev_hash,
        hash=entry.hash,
    )


class AuditVerifyOut(BaseModel):
    intact: bool
    entries: int
    first_bad_seq: int | None
    checked_at: str


def audit_verify_out(v: AuditVerification) -> AuditVerifyOut:
    return AuditVerifyOut(
        intact=v.intact,
        entries=v.entries,
        first_bad_seq=v.first_bad_seq,
        checked_at=iso_z(v.checked_at),
    )
