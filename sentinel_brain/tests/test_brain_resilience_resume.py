"""Crash-resume (Phase 11, D-076): a restarted brain continues every incident from its persisted
state and never executes an action twice.

Each test builds the state a killed brain leaves behind (synthetic S5: inventory latency ->
fallback RCA dependency_failure -> isolate_service(inventory), then restart_service), starts a
fresh `RemediationAgent` on the same SQLite database ("the restarted brain") and checks what it
does. `LedgerExecutor` has the real executor's idempotency semantics (D-007, D-049): a repeated
idempotency key never runs again; it returns the first run's result as `duplicate`.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from sentinel_brain.agents.monitor import MonitorAgent
from sentinel_brain.agents.remediation import RemediationAgent
from sentinel_brain.api.ids import format_id
from sentinel_brain.api.remediation_common import action_out, approval_out
from sentinel_brain.api.state import AppState
from sentinel_brain.audit.log import HashChainAuditLog
from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import load_catalog
from sentinel_brain.correlation.changes import ChangeTracker
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.db.remediation_repo import RemediationRepo
from sentinel_brain.db.verification_repo import VerificationRepo
from sentinel_brain.detection.config import load_detection_config
from sentinel_brain.detection.engine import DetectionEngine
from sentinel_brain.investigation.trace import RepoTraceSink
from sentinel_brain.policy.config import load_policy_config
from sentinel_brain.policy.engine import RulePolicyEngine
from sentinel_brain.policy.model import ActionRow, ActionState, ExecResult, Simulation, Ticket
from sentinel_brain.settings import (
    DEFAULT_DETECTION_PATH,
    DEFAULT_POLICY_PATH,
    DEFAULT_SERVICES_PATH,
    BrainSettings,
)
from sentinel_brain.tests.incidents_support import migrated_repo
from sentinel_brain.tests.remediation_support import add_incident
from sentinel_brain.tests.test_brain_investigation_agent import _s5_incident
from sentinel_brain.tests.test_brain_monitor import World
from sentinel_brain.tests.test_brain_remediation_agent import ForceAuto
from sentinel_brain.tests.test_brain_remediation_verify import ScriptedVerifier
from sentinel_brain.verification.model import (
    Outcome,
    PreAction,
    ProgressCallback,
    VerificationResult,
)

CATALOG = load_catalog(DEFAULT_SERVICES_PATH)


class LedgerExecutor:
    """Fake executor with the real one's idempotency ledger. `gate` holds every run until set
    (an action still running on the executor while the brain dies)."""

    def __init__(self, gate: asyncio.Event | None = None) -> None:
        self.gate = gate
        self.sent: list[Ticket] = []  # every ticket received (re-sends included)
        self.runs: list[str] = []  # idempotency keys actually executed
        self.received = asyncio.Event()
        self._done: dict[str, ExecResult] = {}
        self._inflight: dict[str, asyncio.Task[ExecResult]] = {}

    def ran_while_brain_was_down(self, key: str, action_id: str = "isolate_service") -> None:
        self.runs.append(key)
        self._done[key] = ExecResult("TKT-0badc0de", key, "succeeded", {"action": action_id})

    async def _run(self, ticket: Ticket) -> ExecResult:
        self.runs.append(ticket.idempotency_key)
        if self.gate is not None:
            await self.gate.wait()
        result = ExecResult(
            ticket.ticket_id,
            ticket.idempotency_key,
            "succeeded",
            {"containers": [f"sentinel-{ticket.params.get('service')}-1"]},
        )
        self._done[ticket.idempotency_key] = result
        return result

    async def execute(self, ticket: Ticket) -> ExecResult:
        self.sent.append(ticket)
        self.received.set()
        key = ticket.idempotency_key
        first = self._done.get(key)
        if first is None and key in self._inflight:  # wait for the first run (key lock)
            first = await asyncio.shield(self._inflight[key])
        if first is not None:
            return ExecResult(first.ticket_id, key, "duplicate", first.result)
        task = asyncio.create_task(self._run(ticket))  # keeps running if the caller dies
        self._inflight[key] = task
        return await asyncio.shield(task)

    async def simulate(self, ticket: Ticket) -> Simulation:
        return Simulation(ticket.action_id, (), ())

    async def health(self) -> str:
        return "ok"

    async def aclose(self) -> None:
        return None


class RecordingVerifier(ScriptedVerifier):
    """ScriptedVerifier that also keeps the PreAction each verification started from."""

    def __init__(self, outcomes: Sequence[Outcome]) -> None:
        super().__init__(outcomes)
        self.pre: list[PreAction] = []

    async def verify(
        self,
        action_id: str,
        params: Mapping[str, Any],
        root_service: str,
        pre: PreAction,
        *,
        window_s: float,
        on_progress: ProgressCallback | None = None,
    ) -> VerificationResult:
        self.pre.append(pre)
        return await super().verify(
            action_id, params, root_service, pre, window_s=window_s, on_progress=on_progress
        )


@dataclass
class Env:
    repo: IncidentRepo
    store: RemediationRepo
    verifications: VerificationRepo
    audit: HashChainAuditLog
    world: World
    bus: EventBus
    incident: int

    def brain(
        self, executor: LedgerExecutor, verifier: ScriptedVerifier, *, force_auto: bool = True
    ) -> RemediationAgent:
        """One brain process (a new agent object on the same database)."""
        engine = RulePolicyEngine(load_policy_config(DEFAULT_POLICY_PATH))
        return RemediationAgent(
            repo=self.repo,
            store=self.store,
            engine=ForceAuto(engine) if force_auto else engine,
            executor=executor,
            audit=self.audit,
            bus=self.bus,
            catalog=CATALOG,
            telemetry=self.world.store,
            tracker=ChangeTracker(),
            trace=RepoTraceSink(self.repo, self.bus),
            approval_json=lambda r: approval_out(r).model_dump(mode="json"),
            action_json=lambda r: action_out(r).model_dump(mode="json"),
            clock=lambda: self.world.now,
            verifier=verifier,
            verifications=self.verifications,
            resume_wait_s=0.0,
        )

    async def actions(self) -> list[ActionRow]:
        _, rows, _ = await self.repo.remediation_rows(self.incident)
        return rows

    async def state(self) -> str:
        return (await self.repo.incident_detail(self.incident)).state

    async def crashed_with(self, action_state: ActionState, *incident_states: str) -> ActionRow:
        """The ledger a killed brain leaves: plan + isolate_service(inventory) in
        `action_state`, the incident moved through `incident_states` (from DIAGNOSED)."""
        now = self.world.now
        plan = await self.store.create_plan(
            self.incident,
            None,
            [{"action_id": "isolate_service", "params": {"service": "inventory"}, "tier": "T2"}],
            "T2",
            "auto",
            [],
            [],
            None,
            now,
        )
        key = f"{format_id('INC', self.incident)}:{format_id('PLAN', plan.id)}:0"
        action = await self.store.create_action(
            incident_id=self.incident,
            plan_id=plan.id,
            action_id="isolate_service",
            params={"service": "inventory"},
            risk_tier="T2",
            origin="planner",
            idempotency_key=key,
            state="approved",
            ts=now,
        )
        if action_state != "approved":
            action = await self.store.update_action(
                action.id, state=action_state, ticket_id="TKT-0badc0de", started_at=now
            )
        for state in incident_states:
            await self.repo.transition(self.incident, state, now, f"-> {state} (test)")
        return action


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    world = World()
    bus = EventBus(clock=lambda: world.now)
    settings = BrainSettings.from_env({"LLM_PROVIDER": "none"})
    async with migrated_repo(tmp_path) as repo:
        incident, _ = await _s5_incident(repo, world, bus, settings, via_hook=False)
        assert (await repo.incident_detail(incident)).state == "DIAGNOSED"
        yield Env(
            repo=repo,
            store=RemediationRepo(repo._sm),
            verifications=VerificationRepo(repo._sm),
            audit=HashChainAuditLog(repo._sm, clock=lambda: world.now),
            world=world,
            bus=bus,
            incident=incident,
        )


async def _resume(brain: RemediationAgent) -> dict[int, str]:
    report = await brain.resume()
    await brain.wait_idle()
    return report


async def _audit_events(env: Env) -> list[str]:
    entries, _ = await env.audit.list(limit=500)
    return [e.event for e in entries]


# ---- REMEDIATING ---------------------------------------------------------------------------------


@pytest.mark.parametrize("finished_before_restart", [False, True])
async def test_kill_during_execution_resends_the_same_key_and_runs_once(
    env: Env, finished_before_restart: bool
) -> None:
    """The acceptance case: `docker kill sentinel-brain` while the executor runs the action."""
    gate = asyncio.Event()
    executor = LedgerExecutor(gate)
    brain1 = env.brain(executor, ScriptedVerifier([]))
    planning = asyncio.create_task(brain1.plan(env.incident))
    await asyncio.wait_for(executor.received.wait(), timeout=10)
    planning.cancel()  # the brain dies mid-call; the executor keeps working
    with contextlib.suppress(asyncio.CancelledError):
        await planning
    await brain1.stop()
    (action,) = await env.actions()
    assert action.state == "executing" and await env.state() == "REMEDIATING"
    if finished_before_restart:
        gate.set()
        await asyncio.sleep(0)

    brain2 = env.brain(executor, ScriptedVerifier(["success"]))
    report = await brain2.resume()
    assert "re-send" in report[env.incident] and "same idempotency key" in report[env.incident]
    gate.set()
    await brain2.wait_idle()

    assert executor.runs == [action.idempotency_key]  # executed exactly once
    assert [t.idempotency_key for t in executor.sent] == [action.idempotency_key] * 2
    (done,) = await env.actions()
    assert done.state == "succeeded" and (done.result or {}).get("duplicate") is True
    detail = await env.repo.incident_detail(env.incident)
    assert detail.state == "RESOLVED"
    assert await env.store.incident_attempts(env.incident) == 1
    assert "brain.resumed" in await _audit_events(env)
    trace, _ = await env.repo.list_trace(env.incident, limit=200, offset=0)
    assert any(t["step"] == "resume" for t in trace)


async def test_approved_action_never_sent_is_executed_once(env: Env) -> None:
    action = await env.crashed_with("approved", "REMEDIATING")
    executor = LedgerExecutor()
    brain = env.brain(executor, ScriptedVerifier(["success"]))
    await _resume(brain)
    assert executor.runs == [action.idempotency_key]
    assert [t.idempotency_key for t in executor.sent] == [action.idempotency_key]
    assert (await env.actions())[0].state == "succeeded"
    assert await env.state() == "RESOLVED"


async def test_executing_action_already_run_is_not_run_again(env: Env) -> None:
    action = await env.crashed_with("executing", "REMEDIATING")
    executor = LedgerExecutor()
    executor.ran_while_brain_was_down(action.idempotency_key)
    await _resume(env.brain(executor, ScriptedVerifier(["success"])))
    assert executor.runs == [action.idempotency_key]
    assert len(executor.sent) == 1 and executor.sent[0].idempotency_key == action.idempotency_key
    (done,) = await env.actions()
    assert done.state == "succeeded" and (done.result or {}).get("duplicate") is True
    assert await env.state() == "RESOLVED"


async def test_succeeded_action_before_verifying_is_verified_not_resent(env: Env) -> None:
    await env.crashed_with("succeeded", "REMEDIATING")
    executor = LedgerExecutor()
    verifier = ScriptedVerifier(["success"])
    await _resume(env.brain(executor, verifier))
    assert executor.sent == [] and executor.runs == []
    assert [a for a, _ in verifier.verified] == ["isolate_service"]
    assert await env.store.incident_attempts(env.incident) == 1  # counted exactly once
    detail = await env.repo.incident_detail(env.incident)
    assert detail.state == "RESOLVED"
    assert any("before the brain restart" in t.message for t in detail.timeline)


async def test_failed_action_before_the_restart_fails_the_incident(env: Env) -> None:
    action = await env.crashed_with("approved", "REMEDIATING")
    await env.store.update_action(action.id, state="failed", result={"error": "boom"})
    executor = LedgerExecutor()
    await _resume(env.brain(executor, ScriptedVerifier([])))
    assert executor.sent == [] and await env.state() == "FAILED"


# ---- VERIFYING -----------------------------------------------------------------------------------


async def test_pending_verification_is_completed_from_its_stored_pre_action(env: Env) -> None:
    action = await env.crashed_with("succeeded", "REMEDIATING", "VERIFYING")
    await env.store.bump_attempts(env.incident)
    started = env.world.now
    row = await env.verifications.start_verification(
        action.id,
        60,
        [],
        {"ts": "2026-12-05T10:04:00Z", "inventory.p95_ms": 812.0, "inventory.health": "healthy"},
        started,
    )
    executor = LedgerExecutor()
    verifier = RecordingVerifier(["success"])
    report = await _resume(env.brain(executor, verifier))
    assert report[env.incident] == f"verify {format_id('ACT', action.id)} isolate_service inventory"
    assert executor.sent == []
    (pre,) = verifier.pre
    assert pre.services["inventory"]["p95_ms"] == 812.0
    assert pre.health["inventory"] == "healthy" and pre.baseline == {}
    rows = await env.verifications.list_verifications(env.incident)
    assert [(r.id, r.outcome) for r in rows] == [(row.id, "success")]  # same row, completed
    detail = await env.repo.incident_detail(env.incident)
    assert detail.state == "RESOLVED"
    assert any("resumed after a brain restart" in t.message for t in detail.timeline)


# ---- DIAGNOSED / INVESTIGATING ------------------------------------------------------------------


async def test_diagnosed_without_a_plan_is_planned_on_start(env: Env) -> None:
    executor = LedgerExecutor()
    brain = env.brain(executor, ScriptedVerifier(["success"]))
    await brain.start()  # start() runs resume()
    try:
        await brain.wait_idle()
    finally:
        await brain.stop()
    assert [t.action_id for t in executor.sent] == ["isolate_service"]
    assert len(executor.runs) == 1
    assert await env.state() == "RESOLVED"


async def test_investigating_after_a_failed_verification_gets_the_next_plan(env: Env) -> None:
    action = await env.crashed_with("succeeded", "REMEDIATING", "VERIFYING")
    await env.store.bump_attempts(env.incident)
    now = env.world.now
    row = await env.verifications.start_verification(action.id, 60, [], {}, now)
    await env.verifications.finish_verification(
        row.id,
        VerificationResult("failed", (), {}, now, now, "p95 still 812 ms"),
    )
    await env.repo.transition(env.incident, "INVESTIGATING", now, "verification failed (test)")
    executor = LedgerExecutor()
    report = await _resume(env.brain(executor, ScriptedVerifier(["success"])))
    assert report[env.incident].startswith("next plan after")
    assert [t.action_id for t in executor.sent] == ["restart_service"]  # isolate not re-run
    plans, _, _ = await env.repo.remediation_rows(env.incident)
    assert len(plans) == 2
    assert await env.state() == "RESOLVED"
    assert await env.store.incident_attempts(env.incident) == 2


async def test_monitor_resumes_investigations_that_have_no_plan(env: Env) -> None:
    sm = env.repo._sm
    opened = await add_incident(sm, "opened before the crash")
    investigating = await add_incident(sm, "investigating before the crash")
    replanning = await add_incident(sm, "failed verification before the crash")
    now = env.world.now
    for inc in (investigating, replanning):
        await env.repo.transition(inc, "INVESTIGATING", now, "investigation started")
    await env.store.create_plan(replanning, None, [], "T1", "auto", [], [], None, now)
    resumed: list[int] = []
    state = AppState(
        settings=BrainSettings.from_env({}), catalog=CATALOG, store=env.world.store, bus=env.bus
    )
    monitor = MonitorAgent(
        engine=DetectionEngine(load_detection_config(DEFAULT_DETECTION_PATH), CATALOG),
        repo=env.repo,
        catalog=CATALOG,
        store=env.world.store,
        bus=env.bus,
        state=state,
        on_incident_created=resumed.append,
    )
    await monitor.start()
    await monitor.stop()
    assert resumed == [opened, investigating]


# ---- AWAITING_APPROVAL ---------------------------------------------------------------------------


async def test_pending_approval_keeps_its_expiry(env: Env) -> None:
    executor = LedgerExecutor()
    brain1 = env.brain(executor, ScriptedVerifier([]), force_auto=False)
    await brain1.plan(env.incident)
    assert await env.state() == "AWAITING_APPROVAL"
    (approval,) = (await env.repo.remediation_rows(env.incident))[2]
    brain2 = env.brain(executor, ScriptedVerifier([]), force_auto=False)
    report = await _resume(brain2)
    assert report[env.incident].startswith(f"{format_id('APR', approval.id)} pending until")
    await brain2.tick(check_executor=False)
    assert await env.state() == "AWAITING_APPROVAL"
    env.world.t += int(timedelta(minutes=11).total_seconds() // 5)  # past expires_at (10 min)
    await brain2.tick(check_executor=False)
    detail = await env.repo.incident_detail(env.incident)
    assert detail.state == "ESCALATED" and detail.timeline[-1].kind == "approval_expired"
    assert executor.sent == []


async def test_approval_decided_just_before_the_crash_is_executed(env: Env) -> None:
    executor = LedgerExecutor()
    brain1 = env.brain(executor, ScriptedVerifier([]), force_auto=False)
    await brain1.plan(env.incident)
    (approval,) = (await env.repo.remediation_rows(env.incident))[2]
    # The decision reached the database, then the brain died before acting on it.
    await env.store.decide_approval(approval.id, "approve", "go", "admin", env.world.now)
    brain2 = env.brain(executor, ScriptedVerifier(["success"]), force_auto=False)
    await _resume(brain2)
    assert [t.action_id for t in executor.sent] == ["isolate_service"]
    assert len(executor.runs) == 1
    assert await env.state() == "RESOLVED"


# ---- actions outside active incidents ------------------------------------------------------------


async def test_fix_for_a_closed_incident_is_never_sent(env: Env) -> None:
    await env.crashed_with("approved", "REMEDIATING", "ESCALATED")
    executor = LedgerExecutor()
    await _resume(env.brain(executor, ScriptedVerifier([])))
    assert executor.sent == []
    (action,) = await env.actions()
    assert action.state == "failed" and "not sent" in str((action.result or {}).get("error"))


async def test_interrupted_operator_deploy_is_resent_once(env: Env) -> None:
    key = "OP:deploy:payments:v2:1765000000000"
    deploy = await env.store.create_action(
        incident_id=None,
        plan_id=None,
        action_id="deploy",
        params={"service": "payments", "version": "v2"},
        risk_tier="T2",
        origin="operator",
        idempotency_key=key,
        state="executing",
        ts=env.world.now,
    )
    executor = LedgerExecutor()
    executor.ran_while_brain_was_down(key, "deploy")
    await _resume(env.brain(executor, ScriptedVerifier(["success"])))  # also plans the S5 incident
    assert executor.runs.count(key) == 1
    assert [t.idempotency_key for t in executor.sent].count(key) == 1
    done = await env.store.get_action(deploy.id)
    assert done is not None and done.state == "succeeded"
    # Recorded in the deployment ledger (the synthetic containers still report v1, so the
    # reconciliation that follows makes v1 active again).
    assert "v2" in [d.version for d in await env.store.deployments("payments")]
