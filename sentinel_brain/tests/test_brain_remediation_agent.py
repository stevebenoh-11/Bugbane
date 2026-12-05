"""Remediation agent end to end (no Docker): synthetic S5 -> Monitor -> Investigation (fallback
RCA) -> Remediation agent with the real policy engine, SQLite remediation repo and audit chain, and
a fake executor. Covers approval / reject / expiry / automatic / failure / autonomy-off / deploy.
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from sentinel_brain.agents.remediation import RemediationAgent, candidates, rollback_target
from sentinel_brain.api.remediation_common import action_out, approval_out
from sentinel_brain.audit.log import HashChainAuditLog
from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import load_catalog
from sentinel_brain.correlation.changes import ChangeTracker
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.db.remediation_repo import RemediationRepo
from sentinel_brain.investigation.trace import RepoTraceSink
from sentinel_brain.policy.config import load_policy_config
from sentinel_brain.policy.engine import RulePolicyEngine
from sentinel_brain.policy.model import (
    Decision,
    DeploymentRecord,
    ExecResult,
    PolicyContext,
    PolicyDenied,
    Proposal,
    Simulation,
    Ticket,
    Tier,
)
from sentinel_brain.settings import DEFAULT_POLICY_PATH, DEFAULT_SERVICES_PATH, BrainSettings
from sentinel_brain.tests.brain_api_support import T0
from sentinel_brain.tests.incidents_support import migrated_repo
from sentinel_brain.tests.test_brain_investigation_agent import _s5_incident
from sentinel_brain.tests.test_brain_monitor import World

CATALOG = load_catalog(DEFAULT_SERVICES_PATH)


class FakeExecutor:
    def __init__(self, status: str = "succeeded") -> None:
        self.status = status
        self.executed: list[Ticket] = []
        self.simulated: list[Ticket] = []

    async def execute(self, ticket: Ticket) -> ExecResult:
        self.executed.append(ticket)
        error = "boom" if self.status == "failed" else None
        return ExecResult(
            ticket.ticket_id,
            ticket.idempotency_key,
            self.status,  # type: ignore[arg-type]
            {"containers": [f"sentinel-{ticket.params.get('service')}-1"]},
            error=error,
        )

    async def simulate(self, ticket: Ticket) -> Simulation:
        self.simulated.append(ticket)
        return Simulation(ticket.action_id, (), ())

    async def health(self) -> str:
        return "ok"

    async def aclose(self) -> None:
        return None


class ForceAuto:
    """Wraps the real engine but turns an `approval` into `auto` (to exercise the auto path with
    S5's T2 isolate action)."""

    def __init__(self, inner: RulePolicyEngine) -> None:
        self.inner = inner

    def evaluate(self, proposal: Proposal, ctx: PolicyContext) -> Decision:
        d = self.inner.evaluate(proposal, ctx)
        return dataclasses.replace(d, outcome="auto") if d.outcome == "approval" else d

    def tier_of(self, action_id: str) -> Tier:
        return self.inner.tier_of(action_id)


async def _setup(
    tmp_path: Path, *, executor: FakeExecutor, autonomy: str = "auto", force_auto: bool = False
) -> Any:
    world = World()
    bus = EventBus(clock=lambda: world.now)
    settings = BrainSettings.from_env({"LLM_PROVIDER": "none"})
    ctx = migrated_repo(tmp_path)
    repo: IncidentRepo = await ctx.__aenter__()
    store = RemediationRepo(repo._sm)
    audit = HashChainAuditLog(repo._sm, clock=lambda: world.now)
    engine = RulePolicyEngine(load_policy_config(DEFAULT_POLICY_PATH))
    agent = RemediationAgent(
        repo=repo,
        store=store,
        engine=ForceAuto(engine) if force_auto else engine,
        executor=executor,
        audit=audit,
        bus=bus,
        catalog=CATALOG,
        telemetry=world.store,
        tracker=ChangeTracker(),
        trace=RepoTraceSink(repo, bus),
        approval_json=lambda r: approval_out(r).model_dump(mode="json"),
        action_json=lambda r: action_out(r).model_dump(mode="json"),
        default_autonomy=autonomy,  # type: ignore[arg-type]
        approval_ttl_s=600,
        clock=lambda: world.now,
    )
    incident_id, _ = await _s5_incident(repo, world, bus, settings, via_hook=False)
    return ctx, repo, store, audit, agent, world, bus, incident_id


def _types(bus_sub: Any) -> list[str]:
    out = []
    while not bus_sub.queue.empty():
        out.append(bus_sub.queue.get_nowait().type)
    return out


async def test_s5_isolation_waits_for_approval_then_executes(tmp_path: Path) -> None:
    executor = FakeExecutor()
    ctx, repo, store, audit, agent, _, bus, inc = await _setup(tmp_path, executor=executor)
    sub = bus.subscribe()
    try:
        await agent.plan(inc)
        detail = await repo.incident_detail(inc)
        assert detail.state == "AWAITING_APPROVAL"
        approvals, total = await store.list_approvals(pending=True)
        assert total == 1
        apr = approvals[0]
        card = apr.card
        assert card["what"] == {"action_id": "isolate_service", "params": {"service": "inventory"}}
        assert card["risk_tier"] == "T2"
        assert card["rollback_plan"].startswith("unisolate_service")
        assert "inventory" in card["blast_radius"] and card["evidence"]
        assert executor.executed == []  # nothing runs before a human approves
        assert len(executor.simulated) == 1
        assert "approval.requested" in _types(sub)

        await agent.plan(inc)  # idempotent: one plan per incident
        assert (await store.list_approvals())[1] == 1

        await agent.decide(apr.id, "approve", "matches the cascade evidence", "admin")
        await agent.wait_idle()
        assert len(executor.executed) == 1
        ticket = executor.executed[0]
        assert ticket.action_id == "isolate_service" and ticket.origin == "planner"
        assert ticket.incident_id == f"INC-{inc:04d}"
        actions, _ = await store.list_actions(incident_id=inc)
        assert [a.state for a in actions] == ["succeeded"]
        detail = await repo.incident_detail(inc)
        assert detail.state == "VERIFYING"
        kinds = [t.kind for t in detail.timeline]
        assert {"approval_requested", "approved", "executed"} <= set(kinds)
        assert "action.executed" in _types(sub)
        verification = await audit.verify()
        assert verification.intact and verification.entries >= 5
        events = [e.event for e in (await audit.list(limit=200))[0]]
        assert {"policy.decision", "plan.created", "approval.requested", "approval.decided"} <= set(
            events
        )
        assert "action.executed" in events
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)


async def test_reject_escalates_without_executing(tmp_path: Path) -> None:
    executor = FakeExecutor()
    ctx, repo, store, _, agent, *_rest, inc = await _setup(tmp_path, executor=executor)
    try:
        await agent.plan(inc)
        apr = (await store.list_approvals(pending=True))[0][0]
        await agent.decide(apr.id, "reject", "isolation too risky now", "admin")
        await agent.wait_idle()
        assert executor.executed == []
        assert (await repo.incident_detail(inc)).state == "ESCALATED"
        assert [a.state for a in (await store.list_actions(incident_id=inc))[0]] == ["denied"]
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)


async def test_expired_approval_never_executes(tmp_path: Path) -> None:
    executor = FakeExecutor()
    ctx, repo, store, audit, agent, world, *_rest, inc = await _setup(tmp_path, executor=executor)
    try:
        await agent.plan(inc)
        apr = (await store.list_approvals(pending=True))[0][0]
        for _ in range(125):  # > 600 s of 5 s ticks
            world.tick()
        await agent.tick(check_executor=False)
        assert executor.executed == []
        detail = await repo.incident_detail(inc)
        assert detail.state == "ESCALATED"
        assert "approval_expired" in [t.kind for t in detail.timeline]
        assert (await store.get_approval(apr.id)).status == "expired"
        assert (await audit.verify()).intact
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)


async def test_auto_action_executes_and_failure_escalates(tmp_path: Path) -> None:
    executor = FakeExecutor()
    ctx, repo, store, _, agent, *_rest, inc = await _setup(
        tmp_path, executor=executor, force_auto=True
    )
    try:
        await agent.plan(inc)
        assert len(executor.executed) == 1
        assert (await repo.incident_detail(inc)).state == "VERIFYING"
        assert await store.incident_attempts(inc) == 1
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)

    failing = FakeExecutor(status="failed")
    (tmp_path / "f").mkdir()
    ctx, repo, store, _, agent, *_rest, inc = await _setup(
        tmp_path / "f", executor=failing, force_auto=True
    )
    try:
        await agent.plan(inc)
        detail = await repo.incident_detail(inc)
        assert detail.state == "FAILED"
        assert [a.state for a in (await store.list_actions(incident_id=inc))[0]] == ["failed"]
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)


async def test_autonomy_off_only_recommends(tmp_path: Path) -> None:
    executor = FakeExecutor()
    ctx, repo, store, _, agent, *_rest, inc = await _setup(
        tmp_path, executor=executor, autonomy="off"
    )
    try:
        await agent.plan(inc)
        detail = await repo.incident_detail(inc)
        assert detail.state == "DIAGNOSED"
        assert "planned" in [t.kind for t in detail.timeline]
        assert executor.executed == [] and executor.simulated == []
        assert (await store.list_approvals())[1] == 0
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)


async def test_operator_deploy_records_a_deployment(tmp_path: Path) -> None:
    executor = FakeExecutor()
    ctx, _, store, audit, agent, *_rest = await _setup(tmp_path, executor=executor)
    try:
        await agent.tick(check_executor=False)  # seeds v1 as known-good
        rec = await agent.deploy("payments", "v2", "admin")
        assert (rec.service, rec.version, rec.status, rec.known_good) == (
            "payments",
            "v2",
            "active",
            False,
        )
        assert executor.executed[-1].origin == "operator"
        assert executor.executed[-1].incident_id is None
        deps = await store.deployments("payments")
        assert [d.version for d in deps if d.status == "active"] == ["v2"]
        with pytest.raises(PolicyDenied):
            await agent.deploy("redis", "v9", "admin")  # not a managed service
        # Chaos Lab S8: a backdated deploy labels the container and dates the record.
        when = agent._clock() - timedelta(minutes=45)
        rec = await agent.deploy("payments", "v3", "admin", deployed_at=when)
        assert rec.deployed_at == when.replace(microsecond=0)
        assert executor.executed[-1].params["deployed_at"] == when.strftime("%Y-%m-%dT%H:%M:%SZ")
        assert "deployed_at" not in executor.executed[-2].params
        assert (await audit.verify()).intact
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)


def _dep(i: int, version: str, minutes: int, *, active: bool, good: bool) -> DeploymentRecord:
    return DeploymentRecord(
        i,
        "payments",
        version,
        f"shoplite:{version}",
        T0 + timedelta(minutes=minutes),
        "active" if active else "rolled_back",
        good,
    )


def test_rollback_target_is_the_newest_older_known_good() -> None:
    deps = [
        _dep(1, "v1", 0, active=False, good=True),
        _dep(2, "v3", 5, active=False, good=False),
        _dep(3, "v2", 10, active=True, good=False),
    ]
    assert rollback_target(deps, "payments") == "v1"
    assert rollback_target([_dep(3, "v2", 10, active=True, good=False)], "payments") is None
    assert rollback_target(deps, "orders") is None


def test_candidates_per_category() -> None:
    assert candidates("bad_deployment", "payments", "v1")[0][:2] == (
        "rollback_deployment",
        {"service": "payments", "target_version": "v1"},
    )
    assert candidates("bad_deployment", "payments", None)[0][0] == "notify_oncall"
    assert [c[0] for c in candidates("resource_exhaustion", "orders", None)] == [
        "restart_service",
        "increase_memory_limit",
    ]
    assert candidates("traffic_surge", "gateway", None)[0][0] == "scale_out"
    assert candidates("crash", "inventory", None)[0][0] == "restart_service"
    assert candidates("unknown", "orders", None)[0][0] == "notify_oncall"
