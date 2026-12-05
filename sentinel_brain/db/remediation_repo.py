"""Remediation persistence (Phase 5): plans, the action ledger, approvals, deployments, the autonomy
setting and the incident fields remediation needs. Implements `policy.model.RemediationStore`.

Every public method runs in its own short transaction and returns the contract dataclasses (never
ORM objects), so callers can use the rows after the session is gone. Works on PostgreSQL (prod) and
SQLite (tests).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Final, cast

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel_brain.db.models import (
    ACTION_STATES,
    Action,
    ActionPlan,
    Approval,
    Deployment,
    Incident,
    Setting,
)
from sentinel_brain.policy.model import (
    ActionRow,
    ActionState,
    ApprovalConflict,
    ApprovalDecision,
    ApprovalRow,
    ApprovalStatus,
    AutonomyMode,
    AutonomySetting,
    DeploymentRecord,
    Origin,
    Outcome,
    PlanRow,
    RecentAction,
    Tier,
)

log = logging.getLogger(__name__)

AUTONOMY_MODES: Final = ("off", "suggest", "auto")
AUTONOMY_SETTING_KEY: Final = "autonomy_mode"  # settings.key
USER_LEN: Final = 64


class RemediationRepo:
    """`RemediationStore` over an async sessionmaker."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker
        # One brain process writes deployments; the lock keeps "exactly one active row per
        # service" even when two deploys of the same service race.
        self._deploy_lock = asyncio.Lock()
        # Approval decisions and expiry are serialized in-process too (the conditional UPDATE
        # guards across processes; SQLite would otherwise answer "database is locked").
        self._approval_lock = asyncio.Lock()

    # ---- plans ----------------------------------------------------------------------------------

    async def create_plan(
        self,
        incident_id: int,
        hypothesis_id: int | None,
        steps: Sequence[Mapping[str, Any]],
        risk_tier: Tier,
        policy_decision: Outcome | None,
        policy_reasons: Sequence[str],
        success_criteria: Sequence[Mapping[str, Any]],
        simulation: Mapping[str, Any] | None,
        ts: datetime,
    ) -> PlanRow:
        async with self._sm() as session, session.begin():
            row = ActionPlan(
                incident_id=incident_id,
                hypothesis_id=hypothesis_id,
                steps=[dict(s) for s in steps],
                risk_tier=risk_tier,
                policy_decision=policy_decision,
                policy_reasons=list(policy_reasons),
                success_criteria=[dict(c) for c in success_criteria],
                simulation=dict(simulation) if simulation is not None else None,
                created_at=ts,
            )
            session.add(row)
            await session.flush()
            return _plan(row)

    # ---- action ledger --------------------------------------------------------------------------

    async def create_action(
        self,
        *,
        incident_id: int | None,
        plan_id: int | None,
        action_id: str,
        params: Mapping[str, Any],
        risk_tier: Tier | None,
        origin: Origin,
        idempotency_key: str,
        state: ActionState,
        ts: datetime,
        undo_of: int | None = None,
    ) -> ActionRow:
        """Insert a ledger row; an existing `idempotency_key` returns that row unchanged."""
        existing = await self._action_by_key(idempotency_key)
        if existing is not None:
            return existing
        try:
            async with self._sm() as session, session.begin():
                row = Action(
                    incident_id=incident_id,
                    plan_id=plan_id,
                    action_id=action_id,
                    params=dict(params),
                    risk_tier=risk_tier,
                    origin=origin,
                    undo_of=undo_of,
                    idempotency_key=idempotency_key,
                    state=state,
                    created_at=ts,
                )
                session.add(row)
                await session.flush()
                return _action(row)
        except IntegrityError:
            # Lost a race against another insert with the same key: return the winner.
            existing = await self._action_by_key(idempotency_key)
            if existing is None:
                raise
            return existing

    async def update_action(
        self,
        action_pk: int,
        *,
        state: ActionState,
        ticket_id: str | None = None,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        result: Mapping[str, Any] | None = None,
    ) -> ActionRow:
        """Set `state` and every other field that is not None. LookupError for an unknown pk."""
        async with self._sm() as session, session.begin():
            row = await session.get(Action, action_pk)
            if row is None:
                raise LookupError(f"action {action_pk} not found")
            row.state = state
            if ticket_id is not None:
                row.ticket_id = ticket_id
            if started_at is not None:
                row.started_at = started_at
            if finished_at is not None:
                row.finished_at = finished_at
            if result is not None:
                row.result = dict(result)
            await session.flush()
            return _action(row)

    async def get_action(self, action_pk: int) -> ActionRow | None:
        async with self._sm() as session:
            row = await session.get(Action, action_pk)
            return _action(row) if row is not None else None

    async def list_actions(
        self,
        incident_id: int | None = None,
        state: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[ActionRow], int]:
        """Newest first."""
        if state is not None and state not in ACTION_STATES:
            return [], 0
        query = select(Action)
        count = select(func.count()).select_from(Action)
        if incident_id is not None:
            query = query.where(Action.incident_id == incident_id)
            count = count.where(Action.incident_id == incident_id)
        if state is not None:
            query = query.where(Action.state == state)
            count = count.where(Action.state == state)
        async with self._sm() as session:
            total = int((await session.execute(count)).scalar_one())
            rows = (
                await session.scalars(query.order_by(Action.id.desc()).limit(limit).offset(offset))
            ).all()
            return [_action(r) for r in rows], total

    async def recent_actions(self, since: datetime) -> list[RecentAction]:
        """Ledger rows created at/after `since`, oldest first; `service` = params["service"]."""
        async with self._sm() as session:
            rows = (
                await session.scalars(
                    select(Action).where(Action.created_at >= since).order_by(Action.id)
                )
            ).all()
        out: list[RecentAction] = []
        for r in rows:
            service = (r.params or {}).get("service")
            out.append(
                RecentAction(
                    action_id=r.action_id,
                    service=service if isinstance(service, str) else None,
                    incident_id=r.incident_id,
                    state=cast(ActionState, r.state),
                    at=r.finished_at or r.started_at or r.created_at,
                )
            )
        return out

    async def _action_by_key(self, key: str) -> ActionRow | None:
        async with self._sm() as session:
            row = await session.scalar(select(Action).where(Action.idempotency_key == key))
            return _action(row) if row is not None else None

    # ---- approvals ------------------------------------------------------------------------------

    async def create_approval(
        self,
        incident_id: int,
        action_pk: int,
        card: Mapping[str, Any],
        requested_at: datetime,
        expires_at: datetime,
    ) -> ApprovalRow:
        async with self._sm() as session, session.begin():
            row = Approval(
                incident_id=incident_id,
                action_id=action_pk,
                status="pending",
                card=dict(card),
                requested_at=requested_at,
                expires_at=expires_at,
            )
            session.add(row)
            await session.flush()
            return _approval(row)

    async def get_approval(self, approval_pk: int) -> ApprovalRow | None:
        async with self._sm() as session:
            row = await session.get(Approval, approval_pk)
            return _approval(row) if row is not None else None

    async def list_approvals(
        self, pending: bool | None = None, limit: int = 50, offset: int = 0
    ) -> tuple[list[ApprovalRow], int]:
        """Newest first. `pending=True`: only pending; `False`: only decided/expired."""
        query = select(Approval)
        count = select(func.count()).select_from(Approval)
        if pending is not None:
            cond = Approval.status == "pending" if pending else Approval.status != "pending"
            query = query.where(cond)
            count = count.where(cond)
        async with self._sm() as session:
            total = int((await session.execute(count)).scalar_one())
            rows = (
                await session.scalars(
                    query.order_by(Approval.id.desc()).limit(limit).offset(offset)
                )
            ).all()
            return [_approval(r) for r in rows], total

    async def decide_approval(
        self,
        approval_pk: int,
        decision: ApprovalDecision,
        reason: str,
        decided_by: str,
        ts: datetime,
    ) -> ApprovalRow:
        """pending -> approved | rejected, atomically (a conditional UPDATE, so two concurrent
        decisions cannot both win). ApprovalConflict `approval_expired` when `ts >= expires_at`
        (the row is then marked expired) or it already expired; `already_decided` otherwise.
        LookupError for an unknown pk."""
        status: ApprovalStatus = "approved" if decision == "approve" else "rejected"
        async with self._approval_lock, self._sm() as session, session.begin():
            row = await session.get(Approval, approval_pk)
            if row is None:
                raise LookupError(f"approval {approval_pk} not found")
            if row.status == "pending" and ts >= row.expires_at:
                await session.execute(
                    update(Approval)
                    .where(Approval.id == approval_pk, Approval.status == "pending")
                    .values(status="expired")
                )
                conflict: ApprovalConflict | None = ApprovalConflict(
                    "approval_expired", f"approval {approval_pk} expired"
                )
            else:
                result = await session.execute(
                    update(Approval)
                    .where(Approval.id == approval_pk, Approval.status == "pending")
                    .values(
                        status=status,
                        decision=decision,
                        reason=reason,
                        decided_by=decided_by[:USER_LEN],
                        decided_at=ts,
                    )
                )
                conflict = None
                if _rowcount(result) == 0:
                    await session.refresh(row)
                    conflict = _conflict_for(approval_pk, row.status)
        if conflict is not None:  # raised after commit, so the expiry above is kept
            raise conflict
        fresh = await self.get_approval(approval_pk)
        if fresh is None:  # deleted in between (incident cascade)
            raise LookupError(f"approval {approval_pk} not found")
        return fresh

    async def expire_due(self, now: datetime) -> list[ApprovalRow]:
        """Mark every pending approval with expires_at <= now as expired; return them."""
        async with self._approval_lock, self._sm() as session, session.begin():
            ids = list(
                (
                    await session.scalars(
                        select(Approval.id).where(
                            Approval.status == "pending", Approval.expires_at <= now
                        )
                    )
                ).all()
            )
            if not ids:
                return []
            await session.execute(
                update(Approval)
                .where(Approval.id.in_(ids), Approval.status == "pending")
                .values(status="expired")
                .execution_options(synchronize_session=False)
            )
        async with self._sm() as session:
            rows = (
                await session.scalars(
                    select(Approval)
                    .where(Approval.id.in_(ids), Approval.status == "expired")
                    .order_by(Approval.id)
                )
            ).all()
            return [_approval(r) for r in rows]

    # ---- deployments ----------------------------------------------------------------------------

    async def deployments(self, service: str | None = None) -> list[DeploymentRecord]:
        """Newest first."""
        query = select(Deployment)
        if service is not None:
            query = query.where(Deployment.service == service)
        async with self._sm() as session:
            rows = (
                await session.scalars(
                    query.order_by(Deployment.deployed_at.desc(), Deployment.id.desc())
                )
            ).all()
            return [_deployment(r) for r in rows]

    async def add_deployment(
        self, service: str, version: str, image: str, ts: datetime, known_good: bool = False
    ) -> DeploymentRecord:
        """New `active` row; every previously active row of the service becomes `rolled_back`."""
        async with self._deploy_lock, self._sm() as session, session.begin():
            await session.execute(
                update(Deployment)
                .where(Deployment.service == service, Deployment.status == "active")
                .values(status="rolled_back")
                .execution_options(synchronize_session=False)
            )
            row = Deployment(
                service=service,
                version=version,
                image=image,
                deployed_at=ts,
                status="active",
                known_good=known_good,
            )
            session.add(row)
            await session.flush()
            return _deployment(row)

    async def seed_deployments(
        self, versions: Mapping[str, str], image_for: Mapping[str, str], ts: datetime
    ) -> int:
        """For each service without any deployment row, insert its running version as active and
        known_good. Returns rows written."""
        if not versions:
            return 0
        async with self._deploy_lock, self._sm() as session, session.begin():
            known = set(
                (
                    await session.scalars(
                        select(Deployment.service)
                        .where(Deployment.service.in_(list(versions)))
                        .distinct()
                    )
                ).all()
            )
            written = 0
            for service, version in sorted(versions.items()):
                if service in known or not version:
                    continue
                session.add(
                    Deployment(
                        service=service,
                        version=version,
                        image=image_for.get(service) or "unknown",
                        deployed_at=ts,
                        status="active",
                        known_good=True,
                    )
                )
                written += 1
            return written

    # ---- settings -------------------------------------------------------------------------------

    async def get_autonomy(self) -> AutonomySetting | None:
        """The stored mode, or None when never set (or the stored value is not a known mode)."""
        async with self._sm() as session:
            row = await session.get(Setting, AUTONOMY_SETTING_KEY)
        if row is None:
            return None
        if row.value not in AUTONOMY_MODES:
            log.warning(
                "ignoring stored autonomy_mode %r: not one of %s", row.value, AUTONOMY_MODES
            )
            return None
        return AutonomySetting(
            mode=cast(AutonomyMode, row.value), updated_by=row.updated_by, updated_at=row.updated_at
        )

    async def set_autonomy(self, mode: AutonomyMode, by: str, ts: datetime) -> AutonomySetting:
        if mode not in AUTONOMY_MODES:
            raise ValueError(f"autonomy mode must be one of {AUTONOMY_MODES}, got {mode!r}")
        by = by[:USER_LEN]
        for attempt in range(2):
            try:
                async with self._sm() as session, session.begin():
                    row = await session.get(Setting, AUTONOMY_SETTING_KEY)
                    if row is None:
                        session.add(
                            Setting(
                                key=AUTONOMY_SETTING_KEY, value=mode, updated_by=by, updated_at=ts
                            )
                        )
                    else:
                        row.value = mode
                        row.updated_by = by
                        row.updated_at = ts
                break
            except IntegrityError:  # concurrent first insert: retry as an update
                if attempt:
                    raise
        return AutonomySetting(mode=mode, updated_by=by, updated_at=ts)

    # ---- incident fields ------------------------------------------------------------------------

    async def incident_attempts(self, incident_id: int) -> int:
        async with self._sm() as session:
            attempts = await session.scalar(
                select(Incident.attempts).where(Incident.id == incident_id)
            )
        if attempts is None:
            raise LookupError(f"incident {incident_id} not found")
        return int(attempts)

    async def bump_attempts(self, incident_id: int) -> int:
        """attempts += 1 (atomically, in SQL); returns the new value."""
        async with self._sm() as session, session.begin():
            result = await session.execute(
                update(Incident)
                .where(Incident.id == incident_id)
                .values(attempts=Incident.attempts + 1)
                .execution_options(synchronize_session=False)
            )
            if _rowcount(result) == 0:
                raise LookupError(f"incident {incident_id} not found")
            attempts = await session.scalar(
                select(Incident.attempts).where(Incident.id == incident_id)
            )
        return int(attempts or 0)

    async def set_security_flag(self, incident_id: int, flag: bool) -> None:
        async with self._sm() as session, session.begin():
            result = await session.execute(
                update(Incident)
                .where(Incident.id == incident_id)
                .values(security_flag=flag)
                .execution_options(synchronize_session=False)
            )
            if _rowcount(result) == 0:
                raise LookupError(f"incident {incident_id} not found")


# ---- row mapping --------------------------------------------------------------------------------


def _rowcount(result: Any) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


def _conflict_for(approval_pk: int, status: str) -> ApprovalConflict:
    if status == "expired":
        return ApprovalConflict("approval_expired", f"approval {approval_pk} expired")
    return ApprovalConflict("already_decided", f"approval {approval_pk} is already {status}")


def _plan(r: ActionPlan) -> PlanRow:
    return PlanRow(
        id=r.id,
        incident_id=r.incident_id,
        hypothesis_id=r.hypothesis_id,
        steps=list(r.steps or []),
        risk_tier=cast(Tier, r.risk_tier),
        policy_decision=cast(Outcome | None, r.policy_decision),
        policy_reasons=list(r.policy_reasons or []),
        success_criteria=list(r.success_criteria or []),
        simulation=r.simulation,
        created_at=r.created_at,
    )


def _action(r: Action) -> ActionRow:
    return ActionRow(
        id=r.id,
        incident_id=r.incident_id,
        plan_id=r.plan_id,
        action_id=r.action_id,
        params=dict(r.params or {}),
        risk_tier=cast(Tier | None, r.risk_tier),
        origin=cast(Origin, r.origin),
        undo_of=r.undo_of,
        ticket_id=r.ticket_id,
        idempotency_key=r.idempotency_key,
        state=cast(ActionState, r.state),
        created_at=r.created_at,
        started_at=r.started_at,
        finished_at=r.finished_at,
        result=r.result,
    )


def _approval(r: Approval) -> ApprovalRow:
    return ApprovalRow(
        id=r.id,
        incident_id=r.incident_id,
        action_pk=r.action_id,
        status=cast(ApprovalStatus, r.status),
        card=dict(r.card or {}),
        requested_at=r.requested_at,
        expires_at=r.expires_at,
        decided_by=r.decided_by,
        decision=cast(ApprovalDecision | None, r.decision),
        reason=r.reason,
        decided_at=r.decided_at,
    )


def _deployment(r: Deployment) -> DeploymentRecord:
    return DeploymentRecord(
        id=r.id,
        service=r.service,
        version=r.version,
        image=r.image,
        deployed_at=r.deployed_at,
        status="active" if r.status == "active" else "rolled_back",
        known_good=bool(r.known_good),
    )
