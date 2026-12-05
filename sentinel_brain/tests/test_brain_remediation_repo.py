"""Phase 5 remediation persistence on SQLite: migration 0004, plans, ledger, approvals,
deployments, the autonomy setting and incident attempts/security flag."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import Connection, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel_brain.db.migrate import alembic_config, current_revision
from sentinel_brain.db.models import Approval, Incident
from sentinel_brain.db.remediation_repo import RemediationRepo
from sentinel_brain.db.session import create_engine
from sentinel_brain.policy.model import ApprovalConflict, RemediationStore
from sentinel_brain.tests.remediation_support import (
    action_with_approval,
    add_incident,
    at,
    migrated_sessionmaker,
    sqlite_url,
)


@pytest.fixture
async def sm(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    async with migrated_sessionmaker(tmp_path) as s:
        yield s


@pytest.fixture
def repo(sm: async_sessionmaker[AsyncSession]) -> RemediationRepo:
    return RemediationRepo(sm)


def test_repo_satisfies_the_store_contract(sm: async_sessionmaker[AsyncSession]) -> None:
    store: RemediationStore = RemediationRepo(sm)  # mypy checks the protocol structurally
    assert store is not None


# ---- migration ---------------------------------------------------------------------------------


async def test_migration_0004_is_reversible(tmp_path: Path) -> None:
    async with migrated_sessionmaker(tmp_path):
        pass
    url = sqlite_url(tmp_path)
    assert await asyncio.to_thread(current_revision, url) == "0004"

    def run(target: str, *, down: bool) -> set[str]:
        async def go() -> set[str]:
            engine = create_engine(url)
            try:
                async with engine.begin() as conn:

                    def step(sync_conn: Connection) -> set[str]:
                        cfg = alembic_config(url)
                        cfg.attributes["connection"] = sync_conn
                        (command.downgrade if down else command.upgrade)(cfg, target)
                        return set(inspect(sync_conn).get_table_names())

                    return await conn.run_sync(step)
            finally:
                await engine.dispose()

        return asyncio.run(go())

    tables = await asyncio.to_thread(run, "0003", down=True)
    assert "settings" not in tables and "actions" in tables
    tables = await asyncio.to_thread(run, "head", down=False)
    assert "settings" in tables
    assert await asyncio.to_thread(current_revision, url) == "0004"


# ---- plans and the action ledger ---------------------------------------------------------------


async def test_create_plan_round_trips(
    repo: RemediationRepo, sm: async_sessionmaker[AsyncSession]
) -> None:
    inc = await add_incident(sm)
    plan = await repo.create_plan(
        inc,
        None,
        [{"action_id": "restart_service", "params": {"service": "orders"}, "tier": "T1"}],
        "T1",
        "auto",
        ["T1 action", "confidence 0.84 >= 0.7"],
        [{"service": "orders", "signal": "p95_ms", "op": "<=", "threshold": 99.6}],
        {"changes": [], "warnings": []},
        at(5),
    )
    assert plan.id == 1 and plan.incident_id == inc and plan.risk_tier == "T1"
    assert plan.policy_decision == "auto"
    assert list(plan.policy_reasons) == ["T1 action", "confidence 0.84 >= 0.7"]
    assert plan.steps[0]["action_id"] == "restart_service"
    assert plan.simulation == {"changes": [], "warnings": []}
    assert plan.created_at == at(5)


async def test_idempotency_key_returns_the_existing_row_unchanged(
    repo: RemediationRepo, sm: async_sessionmaker[AsyncSession]
) -> None:
    inc = await add_incident(sm)
    first = await repo.create_action(
        incident_id=inc,
        plan_id=None,
        action_id="restart_service",
        params={"service": "orders"},
        risk_tier="T1",
        origin="planner",
        idempotency_key="INC-0001:PLAN-0001:0",
        state="pending",
        ts=at(0),
    )
    again = await repo.create_action(
        incident_id=inc,
        plan_id=None,
        action_id="scale_out",
        params={"service": "payments"},
        risk_tier="T2",
        origin="operator",
        idempotency_key="INC-0001:PLAN-0001:0",
        state="approved",
        ts=at(9),
    )
    assert again == first
    rows, total = await repo.list_actions()
    assert total == 1 and rows[0].action_id == "restart_service"


async def test_concurrent_creates_with_one_key_make_one_row(
    repo: RemediationRepo, sm: async_sessionmaker[AsyncSession]
) -> None:
    inc = await add_incident(sm)
    rows = await asyncio.gather(
        *(
            repo.create_action(
                incident_id=inc,
                plan_id=None,
                action_id="restart_service",
                params={"service": "orders"},
                risk_tier="T1",
                origin="planner",
                idempotency_key="same",
                state="pending",
                ts=at(0),
            )
            for _ in range(4)
        )
    )
    assert len({r.id for r in rows}) == 1
    assert (await repo.list_actions())[1] == 1


async def test_update_action_sets_only_given_fields(
    repo: RemediationRepo, sm: async_sessionmaker[AsyncSession]
) -> None:
    inc = await add_incident(sm)
    a = await repo.create_action(
        incident_id=inc,
        plan_id=None,
        action_id="restart_service",
        params={"service": "orders"},
        risk_tier="T1",
        origin="planner",
        idempotency_key="k1",
        state="pending",
        ts=at(0),
    )
    started = await repo.update_action(
        a.id, state="executing", ticket_id="TKT-0000beef", started_at=at(1)
    )
    assert (started.state, started.ticket_id, started.started_at) == (
        "executing",
        "TKT-0000beef",
        at(1),
    )
    done = await repo.update_action(
        a.id, state="succeeded", finished_at=at(3), result={"container": "sentinel-orders-1"}
    )
    assert done.ticket_id == "TKT-0000beef" and done.started_at == at(1)
    assert done.finished_at == at(3) and done.result == {"container": "sentinel-orders-1"}
    assert await repo.get_action(a.id) == done
    assert await repo.get_action(999) is None
    with pytest.raises(LookupError):
        await repo.update_action(999, state="failed")


async def test_list_and_recent_actions(
    repo: RemediationRepo, sm: async_sessionmaker[AsyncSession]
) -> None:
    inc1, inc2 = await add_incident(sm), await add_incident(sm, "second")
    for i, (inc, name, state) in enumerate(
        [
            (inc1, "restart_service", "succeeded"),
            (inc1, "scale_out", "failed"),
            (inc2, "notify_oncall", "succeeded"),
            (None, "deploy", "succeeded"),
        ]
    ):
        params = {"channel": "ops"} if name == "notify_oncall" else {"service": "orders"}
        a = await repo.create_action(
            incident_id=inc,
            plan_id=None,
            action_id=name,
            params=params,
            risk_tier="T1",
            origin="operator" if inc is None else "planner",
            idempotency_key=f"k{i}",
            state="pending",
            ts=at(i * 10),
        )
        await repo.update_action(a.id, state=state, finished_at=at(i * 10 + 2))  # type: ignore[arg-type]

    rows, total = await repo.list_actions(incident_id=inc1)
    assert total == 2 and [r.action_id for r in rows] == ["scale_out", "restart_service"]
    rows, total = await repo.list_actions(state="succeeded", limit=1)
    assert total == 3 and [r.action_id for r in rows] == ["deploy"]
    rows, total = await repo.list_actions(limit=2, offset=2)
    assert total == 4 and [r.action_id for r in rows] == ["scale_out", "restart_service"]
    assert await repo.list_actions(state="bogus") == ([], 0)

    recent = await repo.recent_actions(at(10))
    assert [(r.action_id, r.service, r.state) for r in recent] == [
        ("scale_out", "orders", "failed"),
        ("notify_oncall", None, "succeeded"),
        ("deploy", "orders", "succeeded"),
    ]
    assert recent[0].at == at(12) and recent[0].incident_id == inc1


# ---- approvals ---------------------------------------------------------------------------------


async def test_decide_approval_once(
    repo: RemediationRepo, sm: async_sessionmaker[AsyncSession]
) -> None:
    inc = await add_incident(sm)
    action_pk, apr = await action_with_approval(repo, inc, "k1")
    pending = await repo.get_approval(apr)
    assert pending is not None and pending.status == "pending" and pending.action_pk == action_pk

    row = await repo.decide_approval(apr, "approve", "evidence matches", "admin", at(30))
    assert (row.status, row.decision, row.reason, row.decided_by, row.decided_at) == (
        "approved",
        "approve",
        "evidence matches",
        "admin",
        at(30),
    )
    with pytest.raises(ApprovalConflict) as err:
        await repo.decide_approval(apr, "reject", "changed my mind", "admin", at(40))
    assert err.value.code == "already_decided"
    assert (await repo.get_approval(apr)) == row
    with pytest.raises(LookupError):
        await repo.decide_approval(999, "approve", "nope nope", "admin", at(40))


async def test_reject_sets_rejected(
    repo: RemediationRepo, sm: async_sessionmaker[AsyncSession]
) -> None:
    inc = await add_incident(sm)
    _, apr = await action_with_approval(repo, inc, "k1")
    row = await repo.decide_approval(apr, "reject", "too risky", "ops", at(5))
    assert (row.status, row.decision) == ("rejected", "reject")


async def test_deciding_after_expiry_marks_expired(
    repo: RemediationRepo, sm: async_sessionmaker[AsyncSession]
) -> None:
    inc = await add_incident(sm)
    _, apr = await action_with_approval(repo, inc, "k1", ttl_s=60)
    with pytest.raises(ApprovalConflict) as err:
        await repo.decide_approval(apr, "approve", "too late now", "admin", at(60))
    assert err.value.code == "approval_expired"
    row = await repo.get_approval(apr)
    assert row is not None and row.status == "expired" and row.decision is None
    with pytest.raises(ApprovalConflict) as err:  # still expired, even "in time" now
        await repo.decide_approval(apr, "approve", "try again", "admin", at(1))
    assert err.value.code == "approval_expired"


async def test_concurrent_decisions_have_one_winner(
    repo: RemediationRepo, sm: async_sessionmaker[AsyncSession]
) -> None:
    inc = await add_incident(sm)
    _, apr = await action_with_approval(repo, inc, "k1")
    results = await asyncio.gather(
        repo.decide_approval(apr, "approve", "approve it", "a", at(1)),
        repo.decide_approval(apr, "reject", "reject it", "b", at(1)),
        return_exceptions=True,
    )
    wins = [r for r in results if not isinstance(r, BaseException)]
    losses = [r for r in results if isinstance(r, ApprovalConflict)]
    assert len(wins) == 1 and len(losses) == 1 and losses[0].code == "already_decided"


async def test_expire_due_and_list_approvals(
    repo: RemediationRepo, sm: async_sessionmaker[AsyncSession]
) -> None:
    inc = await add_incident(sm)
    _, a1 = await action_with_approval(repo, inc, "k1", ttl_s=60)
    _, a2 = await action_with_approval(repo, inc, "k2", ttl_s=600)
    _, a3 = await action_with_approval(repo, inc, "k3", ttl_s=30)
    await repo.decide_approval(a3, "approve", "quick yes", "admin", at(10))

    expired = await repo.expire_due(at(60))
    assert [(r.id, r.status) for r in expired] == [(a1, "expired")]
    assert await repo.expire_due(at(60)) == []

    rows, total = await repo.list_approvals(pending=True)
    assert total == 1 and [r.id for r in rows] == [a2]
    rows, total = await repo.list_approvals(pending=False)
    assert total == 2 and [r.id for r in rows] == [a3, a1]
    rows, total = await repo.list_approvals(limit=1, offset=1)
    assert total == 3 and [r.id for r in rows] == [a2]
    async with sm() as session:
        statuses = (await session.scalars(select(Approval.status).order_by(Approval.id))).all()
    assert list(statuses) == ["expired", "pending", "approved"]


# ---- deployments -------------------------------------------------------------------------------


async def test_seed_deployments_only_when_empty(repo: RemediationRepo) -> None:
    versions = {"orders": "v1", "payments": "v1"}
    images = {"orders": "shoplite:v1", "payments": "shoplite:v1"}
    assert await repo.seed_deployments(versions, images, at(0)) == 2
    assert await repo.seed_deployments(versions, images, at(5)) == 0
    assert await repo.seed_deployments({**versions, "inventory": "v1"}, images, at(5)) == 1
    deps = await repo.deployments()
    assert {d.service for d in deps} == {"orders", "payments", "inventory"}
    assert all(d.status == "active" and d.known_good for d in deps)
    inventory = await repo.deployments("inventory")
    assert inventory[0].image == "unknown" and inventory[0].deployed_at == at(5)


async def test_add_deployment_keeps_one_active_row_per_service(repo: RemediationRepo) -> None:
    await repo.seed_deployments({"payments": "v1", "orders": "v1"}, {}, at(0))
    v2 = await repo.add_deployment("payments", "v2", "shoplite:v2", at(10))
    assert (v2.status, v2.known_good, v2.version) == ("active", False, "v2")
    back = await repo.add_deployment("payments", "v1", "shoplite:v1", at(20), known_good=True)

    payments = await repo.deployments("payments")
    assert [(d.version, d.status) for d in payments] == [
        ("v1", "active"),
        ("v2", "rolled_back"),
        ("v1", "rolled_back"),
    ]
    assert payments[0] == back
    orders = await repo.deployments("orders")
    assert [d.status for d in orders] == ["active"]


async def test_concurrent_deploys_leave_one_active(repo: RemediationRepo) -> None:
    await asyncio.gather(
        *(repo.add_deployment("orders", f"v{i}", f"shoplite:v{i}", at(i)) for i in range(5))
    )
    active = [d for d in await repo.deployments("orders") if d.status == "active"]
    assert len(active) == 1


# ---- settings ----------------------------------------------------------------------------------


async def test_autonomy_persists(tmp_path: Path) -> None:
    async with migrated_sessionmaker(tmp_path) as sm:
        repo = RemediationRepo(sm)
        assert await repo.get_autonomy() is None
        first = await repo.set_autonomy("suggest", "admin", at(0))
        assert (first.mode, first.updated_by, first.updated_at) == ("suggest", "admin", at(0))
        await repo.set_autonomy("off", "ops", at(5))
    async with migrated_sessionmaker(tmp_path) as sm:  # a new process sees the stored value
        stored = await RemediationRepo(sm).get_autonomy()
    assert stored is not None
    assert (stored.mode, stored.updated_by, stored.updated_at) == ("off", "ops", at(5))


async def test_set_autonomy_rejects_unknown_mode(repo: RemediationRepo) -> None:
    with pytest.raises(ValueError, match="autonomy mode"):
        await repo.set_autonomy("yolo", "admin", at(0))  # type: ignore[arg-type]


# ---- incident fields ---------------------------------------------------------------------------


async def test_attempts_and_security_flag(
    repo: RemediationRepo, sm: async_sessionmaker[AsyncSession]
) -> None:
    inc = await add_incident(sm)
    assert await repo.incident_attempts(inc) == 0
    assert await repo.bump_attempts(inc) == 1
    assert await repo.bump_attempts(inc) == 2
    assert await repo.incident_attempts(inc) == 2
    await repo.set_security_flag(inc, True)
    async with sm() as session:
        row = await session.get(Incident, inc)
        assert row is not None and row.security_flag is True and row.attempts == 2
    for call in (
        repo.incident_attempts(999),
        repo.bump_attempts(999),
        repo.set_security_flag(999, True),
    ):
        with pytest.raises(LookupError):
            await call
