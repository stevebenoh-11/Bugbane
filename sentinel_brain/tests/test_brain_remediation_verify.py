"""Remediation agent + Verifier + knowledge base (Phase 6, BUILD_PLAN 8.7/8.8), no Docker.

Synthetic S5 (inventory latency cascade) -> fallback RCA dependency_failure -> candidates
isolate_service(inventory) then restart_service(inventory). A scripted Verifier decides each
attempt's outcome; verification rows and the KB use the real SQLite repositories.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sentinel_brain.agents.remediation import RemediationAgent, candidates
from sentinel_brain.api.remediation_common import action_out, approval_out
from sentinel_brain.audit.log import HashChainAuditLog
from sentinel_brain.bus import EventBus
from sentinel_brain.correlation.changes import ChangeTracker
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.db.remediation_repo import RemediationRepo
from sentinel_brain.db.verification_repo import VerificationRepo
from sentinel_brain.investigation.trace import RepoTraceSink
from sentinel_brain.kb.fingerprint import fingerprint_from_detail
from sentinel_brain.kb.repo import KBRepo
from sentinel_brain.policy.config import load_policy_config
from sentinel_brain.policy.engine import RulePolicyEngine
from sentinel_brain.policy.model import UndoConflict
from sentinel_brain.settings import DEFAULT_POLICY_PATH, BrainSettings
from sentinel_brain.tests.incidents_support import migrated_repo
from sentinel_brain.tests.test_brain_investigation_agent import _s5_incident
from sentinel_brain.tests.test_brain_monitor import World
from sentinel_brain.tests.test_brain_remediation_agent import CATALOG, FakeExecutor, ForceAuto
from sentinel_brain.verification.model import (
    Criterion,
    CriterionResult,
    Outcome,
    PreAction,
    ProgressCallback,
    VerificationResult,
)


class ScriptedVerifier:
    """`Verifier` whose outcomes come from a script (one per verified action, in order)."""

    def __init__(self, outcomes: Sequence[Outcome]) -> None:
        self.outcomes = list(outcomes)
        self.verified: list[tuple[str, dict[str, Any]]] = []
        self.progress_calls = 0

    def capture(
        self, services: Sequence[str], now: datetime, *, incident_start: datetime | None = None
    ) -> PreAction:
        return PreAction(
            ts=now,
            services={s: {"p95_ms": 900.0} for s in services},
            health={s: "healthy" for s in services},
            baseline={s: {"p95_ms": (40.0, 5.0)} for s in services},
        )

    def criteria_for(
        self, action_id: str, params: Mapping[str, Any], root_service: str, pre: PreAction
    ) -> list[Criterion]:
        svc = str(params.get("service") or root_service)
        return [Criterion(svc, "p95_ms", "<=", 48.0, f"{svc} p95 <= 1.2x baseline (48.0 ms)")]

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
        self.verified.append((action_id, dict(params)))
        outcome: Outcome = self.outcomes.pop(0) if self.outcomes else "success"
        crit = self.criteria_for(action_id, params, root_service, pre)[0]
        observed = 42.0 if outcome == "success" else 950.0
        if on_progress is not None:
            self.progress_calls += 1
            await on_progress({"outcome": "pending", "criteria": [], "samples": {}, "elapsed_s": 5})
        return VerificationResult(
            outcome=outcome,
            criteria=(CriterionResult(crit, observed, outcome == "success"),),
            samples={f"{crit.service}.p95_ms": [("2026-12-05T10:00:05Z", observed)]},
            started_at=pre.ts,
            finished_at=pre.ts,
            reason="all criteria met" if outcome == "success" else f"p95 {observed} ms > 48 ms",
        )


async def _setup(tmp_path: Path, verifier: ScriptedVerifier, **kw: Any) -> Any:
    world = World()
    bus = EventBus(clock=lambda: world.now)
    settings = BrainSettings.from_env({"LLM_PROVIDER": "none"})
    ctx = migrated_repo(tmp_path)
    repo: IncidentRepo = await ctx.__aenter__()
    store = RemediationRepo(repo._sm)
    verifications = VerificationRepo(repo._sm)
    kb = KBRepo(repo._sm)
    executor = FakeExecutor()
    progress: dict[int, Mapping[str, Any]] = {}
    agent = RemediationAgent(
        repo=repo,
        store=store,
        engine=ForceAuto(RulePolicyEngine(load_policy_config(DEFAULT_POLICY_PATH))),
        executor=executor,
        audit=HashChainAuditLog(repo._sm, clock=lambda: world.now),
        bus=bus,
        catalog=CATALOG,
        telemetry=world.store,
        tracker=ChangeTracker(),
        trace=RepoTraceSink(repo, bus),
        approval_json=lambda r: approval_out(r).model_dump(mode="json"),
        action_json=lambda r: action_out(r).model_dump(mode="json"),
        clock=lambda: world.now,
        verifier=verifier,
        verifications=verifications,
        kb=kb,
        progress=progress,
        **kw,
    )
    incident_id, _ = await _s5_incident(repo, world, bus, settings, via_hook=False)
    return ctx, repo, store, verifications, kb, executor, agent, bus, incident_id


def _drain(sub: Any) -> list[Any]:
    out = []
    while not sub.queue.empty():
        out.append(sub.queue.get_nowait())
    return out


async def test_success_resolves_and_records_the_kb(tmp_path: Path) -> None:
    verifier = ScriptedVerifier(["success"])
    ctx, repo, _store, verifications, kb, executor, agent, bus, inc = await _setup(
        tmp_path, verifier
    )
    sub = bus.subscribe()
    try:
        await agent.plan(inc)
        await agent.wait_idle()
        detail = await repo.incident_detail(inc)
        assert detail.state == "RESOLVED"
        assert [t.action_id for t in executor.executed] == ["isolate_service"]
        rows = await verifications.list_verifications(inc)
        assert [r.outcome for r in rows] == ["success"]
        assert {"verifying", "verified"} <= {t.kind for t in detail.timeline}
        assert detail.mttr_s is not None
        updates = [e for e in _drain(sub) if e.type == "verification.update"]
        assert [u.data["outcome"] for u in updates] == ["pending", "pending", "success"]
        entries, total = await kb.list()
        assert total == 1
        assert entries[0].resolution_action_id == "isolate_service"
        assert (entries[0].success_count, entries[0].failure_count) == (1, 0)
        trace, _ = await repo.list_trace(inc, limit=200, offset=0)
        assert any(t["agent"] == "verifier" and t["ok"] for t in trace)
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)


async def test_failed_verification_tries_the_next_plan(tmp_path: Path) -> None:
    verifier = ScriptedVerifier(["failed", "success"])
    ctx, repo, _store, verifications, kb, executor, agent, _, inc = await _setup(tmp_path, verifier)
    try:
        await agent.plan(inc)
        await agent.wait_idle()
        assert [t.action_id for t in executor.executed] == ["isolate_service", "restart_service"]
        detail = await repo.incident_detail(inc)
        assert detail.state == "RESOLVED"
        kinds = [t.kind for t in detail.timeline]
        assert kinds.index("verification_failed") < kinds.index("verified")
        assert any("re-diagnosis" in t.message for t in detail.timeline)
        plans, _, _ = await repo.remediation_rows(inc)
        assert len(plans) == 2
        outcomes = [r.outcome for r in await verifications.list_verifications(inc)]
        assert outcomes == ["failed", "success"]
        entries, _ = await kb.list()
        by_action = {e.resolution_action_id: (e.success_count, e.failure_count) for e in entries}
        assert by_action == {"isolate_service": (0, 1), "restart_service": (1, 0)}
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)


async def test_worse_undoes_the_action_then_tries_the_next_plan(tmp_path: Path) -> None:
    verifier = ScriptedVerifier(["worse", "success"])
    ctx, repo, store, _, _, executor, agent, _, inc = await _setup(tmp_path, verifier)
    try:
        await agent.plan(inc)
        await agent.wait_idle()
        assert [t.action_id for t in executor.executed] == [
            "isolate_service",
            "unisolate_service",
            "restart_service",
        ]
        actions, _ = await store.list_actions(incident_id=inc)
        by_id = {a.action_id: a for a in actions}
        assert by_id["isolate_service"].state == "undone"
        assert by_id["unisolate_service"].undo_of == by_id["isolate_service"].id
        detail = await repo.incident_detail(inc)
        assert "undone" in {t.kind for t in detail.timeline}
        assert detail.state == "RESOLVED"
        # An undone action cannot be undone again; a restart has no inverse.
        for action in (by_id["isolate_service"], by_id["restart_service"]):
            try:
                await agent.undo(action.id, "operator undo", "admin")
            except UndoConflict:
                pass
            else:
                raise AssertionError(f"{action.action_id} undo should conflict")
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)


async def test_attempt_cap_escalates(tmp_path: Path) -> None:
    verifier = ScriptedVerifier(["failed", "failed", "failed"])
    ctx, repo, _, _verifications, _, executor, agent, _, inc = await _setup(
        tmp_path, verifier, max_attempts=1
    )
    try:
        await agent.plan(inc)
        await agent.wait_idle()
        assert len(executor.executed) == 1
        detail = await repo.incident_detail(inc)
        assert detail.state == "ESCALATED"
        assert "1 remediation attempts did not resolve" in detail.timeline[-1].message
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)


async def test_no_candidate_left_escalates(tmp_path: Path) -> None:
    verifier = ScriptedVerifier(["failed", "failed", "failed"])
    ctx, repo, _, verifications, _, executor, agent, _, inc = await _setup(tmp_path, verifier)
    try:
        await agent.plan(inc)
        await agent.wait_idle()
        # S5 has two candidates (isolate, restart): both fail, nothing is left to try.
        assert [t.action_id for t in executor.executed] == ["isolate_service", "restart_service"]
        detail = await repo.incident_detail(inc)
        assert detail.state == "ESCALATED"
        assert "no remediation candidate left" in detail.timeline[-1].message
        assert [r.outcome for r in await verifications.list_verifications(inc)] == [
            "failed",
            "failed",
        ]
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)


async def test_kb_match_boosts_the_plan_that_worked_before(tmp_path: Path) -> None:
    verifier = ScriptedVerifier(["success"])
    ctx, repo, _, _, kb, executor, agent, _, inc = await _setup(tmp_path, verifier)
    try:
        # A similar incident was resolved by restarting inventory (2/2). The KB references a
        # real incident row (FK), so the entry points at this one.
        fp = fingerprint_from_detail(await repo.incident_detail(inc))
        for _ in range(2):
            await kb.record_outcome(
                fp, inc, "restart_service", True, datetime(2026, 12, 1, tzinfo=UTC)
            )
        await agent.plan(inc)
        await agent.wait_idle()
        assert [t.action_id for t in executor.executed] == ["restart_service"]
        detail = await repo.incident_detail(inc)
        assert detail.state == "RESOLVED"
        kb_evidence = [e for e in detail.evidence if e["kind"] == "kb"]
        assert len(kb_evidence) == 1
        assert kb_evidence[0]["payload"]["resolution_action_id"] == "restart_service"
        assert kb_evidence[0]["payload"]["similarity"] == 1.0
        assert f"Seen before: INC-{inc:04d}" in kb_evidence[0]["summary"]
        plans, _, _ = await repo.remediation_rows(inc)
        assert "Seen before" in plans[0].steps[0]["reason"]
        entries, _ = await kb.list()
        assert (entries[0].success_count, entries[0].last_incident_id) == (3, inc)
    finally:
        await agent.stop()
        await ctx.__aexit__(None, None, None)


def test_candidates_offer_a_rollback_when_the_version_is_not_known_good() -> None:
    assert [c[0] for c in candidates("crash", "payments", "v1")] == [
        "restart_service",
        "rollback_deployment",
    ]
    assert [c[0] for c in candidates("crash", "payments", None)] == ["restart_service"]
    assert [c[0] for c in candidates("unknown", "payments", "v1")] == [
        "rollback_deployment",
        "notify_oncall",
    ]
    assert [c[0] for c in candidates("bad_deployment", "payments", "v1")] == ["rollback_deployment"]
