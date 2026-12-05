"""Remediation agent (BUILD_PLAN 6.2 "Planner -> Policy Engine -> Executor", 8.6, 8.7): DIAGNOSED ->
plan -> policy -> auto | approval | deny -> executor -> VERIFYING -> RESOLVED | next plan.

  * Planner (deterministic, D-046): the top CONCLUSIVE hypothesis's category picks catalog actions
    in order (e.g. bad_deployment -> rollback to the newest older known-good version); the first one
    the policy does not deny becomes the plan. INCONCLUSIVE diagnoses never get here. A knowledge
    base match (similar incident, >= 0.75) moves the action that resolved it to the front (8.8).
  * Policy: every proposal is evaluated by the rule engine (tiers, confidence gate, quarantined
    telemetry, cooldowns, rate limits, known-good rollback targets, autonomy mode).
  * auto -> REMEDIATING -> signed ticket -> executor -> VERIFYING -> Verifier (8.7, D-006):
    success -> RESOLVED; failed -> re-diagnosis + next plan; worse -> undo (when the catalog has
    an inverse) + next plan; 3 attempts or no candidate left -> ESCALATED. Outcomes feed the KB.
    approval -> AWAITING_APPROVAL with an approval card; `decide()` executes or escalates; expired
    approvals escalate. deny -> ESCALATED (autonomy `off`: recommendation only, stays DIAGNOSED).
  * Operator deploys (`POST /api/deploy`) and undos use the same policy + ticket path (operator).

Everything is audited (hash chain), traced (`agent.trace`) and published on the bus.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sentinel_brain.api.ids import format_id
from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import Catalog
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.correlation.changes import ChangeTracker
from sentinel_brain.db.incident_repo import IncidentDetail, IncidentRepo
from sentinel_brain.db.verification_repo import verification_out
from sentinel_brain.investigation.model import EvidenceDraft, TraceSink, TraceStep
from sentinel_brain.kb.fingerprint import fingerprint_from_detail
from sentinel_brain.kb.model import Fingerprint, KBMatch, KnowledgeBase
from sentinel_brain.kb.repo import kb_match_label, kb_match_out
from sentinel_brain.policy.model import (
    ActionRow,
    ApprovalDecision,
    ApprovalRow,
    AuditSink,
    AutonomyMode,
    AutonomySetting,
    Decision,
    DeploymentRecord,
    ExecResult,
    ExecutorClient,
    ExecutorError,
    PolicyContext,
    PolicyDenied,
    PolicyEngine,
    Proposal,
    RemediationStore,
    Simulation,
    UndoConflict,
)
from sentinel_brain.policy.tickets import issue
from sentinel_brain.verification.criteria import criteria_json, needs_verification
from sentinel_brain.verification.model import (
    PreAction,
    VerificationResult,
    VerificationStore,
    Verifier,
)
from sentinel_brain.verification.verifier import pre_action_json

log = logging.getLogger("sentinel_brain.agents.remediation")

IMAGE_REPO: Final = "shoplite"
VERIFY_WINDOW_S: Final = 60
RECENT_ACTIONS_S: Final = 3600.0
HOUSEKEEPING_S: Final = 5.0
EXECUTOR_HEALTH_EVERY_S: Final = 10.0
MAX_EVIDENCE_ON_CARD: Final = 5
MAX_ATTEMPTS: Final = 3  # BUILD_PLAN 8.7: three failed attempts -> ESCALATED
KB_BOOST_MIN_SUCCESS: Final = 0.5
# Catalog inverses (auto-undo on `worse`, POST /api/actions/{id}/undo). Restarts, rollbacks, cache
# flushes and memory raises have no safe automatic inverse.
INVERSE_ACTIONS: Final[dict[str, str]] = {
    "scale_out": "scale_in",
    "scale_in": "scale_out",
    "isolate_service": "unisolate_service",
    "unisolate_service": "isolate_service",
}
# BUILD_PLAN 8.7 defaults; the Phase 6 Verifier evaluates them.
DEFAULT_SUCCESS_CRITERIA: Final[tuple[dict[str, Any], ...]] = (
    {"signal": "p95_ms", "op": "<=", "value": "1.2x baseline"},
    {"signal": "error_rate", "op": "<=", "value": "max(1%, 1.5x baseline)"},
    {"signal": "health", "op": "==", "value": "healthy"},
    {"signal": "critical_anomalies", "op": "==", "value": 0},
)
_EXPECTED: Final[dict[str, str]] = {
    "restart_service": "{svc} restarts healthy; p95 and error rate back within baseline for 60 s",
    "scale_out": "{svc} gets one more replica; p95 back under its SLO within 60 s",
    "scale_in": "{svc} loses one replica with no SLO breach",
    "increase_memory_limit": "{svc} memory limit +50%; no OOM, memory below 80% of the new limit",
    "isolate_service": "callers stop waiting on {svc}: gateway p95 and errors back under SLO "
    "(degraded responses)",
    "unisolate_service": "{svc} receives traffic again with no SLO breach",
    "rollback_deployment": "{svc} back on a known-good version; error rate under 1% and p95 under "
    "its SLO within 60 s",
    "flush_cache": "stale cache entries gone; errors back to baseline",
    "notify_oncall": "on-call is notified",
}


def candidates(
    category: str, root: str, rollback_target: str | None
) -> list[tuple[str, dict[str, Any], str]]:
    """Catalog actions for a diagnosis, best first: (action_id, params, why). When `root` runs a
    version that is not known-good (`rollback_target` set), a rollback is always among the
    alternatives: an older deploy is a weaker suspect, not an innocent one (D-005)."""
    found = _category_candidates(category, root, rollback_target)
    if rollback_target is None or any(a == "rollback_deployment" for a, _, _ in found):
        return found
    rollback = (
        "rollback_deployment",
        {"service": root, "target_version": rollback_target},
        f"{root} still runs a version that is not known-good: roll back to {rollback_target}",
    )
    if found and found[-1][0] == "notify_oncall":
        return [*found[:-1], rollback, found[-1]]
    return [*found, rollback]


def _category_candidates(
    category: str, root: str, rollback_target: str | None
) -> list[tuple[str, dict[str, Any], str]]:
    restart = ("restart_service", {"service": root}, f"restart {root} to clear its state")
    notify = (
        "notify_oncall",
        {
            "message": f"{category.replace('_', ' ')} on {root}: no safe automatic fix",
            "severity": "critical",
        },
        "no catalog action fits this category",
    )
    if category == "resource_exhaustion":
        return [
            restart,
            ("increase_memory_limit", {"service": root}, f"give {root} 50% more memory"),
        ]
    if category == "bad_deployment":
        if rollback_target is None:
            return [notify]
        return [
            (
                "rollback_deployment",
                {"service": root, "target_version": rollback_target},
                f"roll {root} back to known-good {rollback_target}",
            )
        ]
    if category == "dependency_failure":
        return [
            ("isolate_service", {"service": root}, f"open the callers' circuit breakers to {root}"),
            restart,
        ]
    if category == "traffic_surge":
        return [("scale_out", {"service": root}, f"add a replica of {root}")]
    if category in ("crash", "db_issue"):
        return [restart]
    return [notify]


def rollback_target(deployments: Sequence[DeploymentRecord], service: str) -> str | None:
    """Newest known-good version of `service` deployed before its active version."""
    rows = [d for d in deployments if d.service == service]
    active = next((d for d in rows if d.status == "active"), None)
    for d in sorted(rows, key=lambda d: d.deployed_at, reverse=True):
        if not d.known_good or (active is not None and d.version == active.version):
            continue
        if active is None or d.deployed_at <= active.deployed_at:
            return d.version
    return None


def _service_of(params: Mapping[str, Any]) -> str | None:
    svc = params.get("service")
    return svc if isinstance(svc, str) else None


def _describe(action_id: str, params: Mapping[str, Any]) -> str:
    extra = ", ".join(f"{k}={v}" for k, v in params.items() if k != "service")
    svc = _service_of(params) or ""
    return " ".join(p for p in (action_id, svc, f"({extra})" if extra else "") if p)


class RemediationAgent:
    """Implements `RemediationService` (the API's entry point) and plans for diagnosed incidents."""

    def __init__(
        self,
        *,
        repo: IncidentRepo,
        store: RemediationStore,
        engine: PolicyEngine,
        executor: ExecutorClient | None,
        audit: AuditSink,
        bus: EventBus,
        catalog: Catalog,
        telemetry: TelemetryStore,
        tracker: ChangeTracker,
        trace: TraceSink,
        approval_json: Callable[[ApprovalRow], dict[str, Any]],
        action_json: Callable[[ActionRow], dict[str, Any]],
        default_autonomy: AutonomyMode = "auto",
        approval_ttl_s: int = 600,
        ticket_ttl_s: int = 300,
        clock: Callable[[], datetime] | None = None,
        verifier: Verifier | None = None,
        verifications: VerificationStore | None = None,
        kb: KnowledgeBase | None = None,
        progress: dict[int, Mapping[str, Any]] | None = None,
        verify_window_s: float = VERIFY_WINDOW_S,
        max_attempts: int = MAX_ATTEMPTS,
    ) -> None:
        """Without `verifier` + `verifications` an executed action leaves the incident VERIFYING
        (Phase 5 behaviour). `progress` is AppState.verification_progress (live windows)."""
        self._repo = repo
        self._store = store
        self._engine = engine
        self._executor = executor
        self._audit = audit
        self._bus = bus
        self._catalog = catalog
        self._telemetry = telemetry
        self._tracker = tracker
        self._trace = trace
        self._approval_json = approval_json
        self._action_json = action_json
        self._default_autonomy = default_autonomy
        self._approval_ttl_s = approval_ttl_s
        self._ticket_ttl_s = ticket_ttl_s
        self._clock = clock or (lambda: datetime.now(UTC))
        self._verifier = verifier
        self._verifications = verifications
        self._kb = kb
        self._progress: dict[int, Mapping[str, Any]] = progress if progress is not None else {}
        self._verify_window_s = verify_window_s
        self._max_attempts = max_attempts
        self.verified = 0
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._busy_services: set[str] = set()
        self._planned_incidents: set[int] = set()
        # Planning-time fingerprints: the KB keys outcomes on what an incident looked like when
        # it was planned (remediation side effects such as restarts must not change it).
        self._fingerprints: dict[int, Fingerprint] = {}
        self._autonomy: AutonomySetting | None = None
        self._executor_status = "disabled" if executor is None else "unknown"
        self._loop_task: asyncio.Task[None] | None = None
        self.planned = 0
        self.executed = 0
        self.last_error: str | None = None

    # ---------- lifecycle ----------
    async def start(self) -> None:
        self._autonomy = await self._store.get_autonomy()
        self._loop_task = asyncio.create_task(self._housekeeping(), name="remediation-housekeeping")

    async def stop(self) -> None:
        tasks = [t for t in (self._loop_task, *self._tasks.values()) if t and not t.done()]
        for t in tasks:
            t.cancel()
        for t in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks.clear()

    async def wait_idle(self) -> None:
        while pending := [t for t in self._tasks.values() if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)

    def schedule(self, incident_id: int) -> None:
        """Investigation hook (CONCLUSIVE diagnosis): plan in the background, once per incident."""
        self._spawn(f"plan-{incident_id}", self.plan(incident_id))

    def _spawn(self, key: str, coro: Any) -> None:
        task = self._tasks.get(key)
        if task is not None and not task.done():
            coro.close()
            return
        self._tasks[key] = asyncio.create_task(self._guard(key, coro), name=f"remediation-{key}")

    async def _guard(self, key: str, coro: Any) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = f"{key}: {type(exc).__name__}: {exc}"
            log.exception("remediation task %s failed", key)

    # ---------- RemediationService ----------
    async def executor_status(self) -> str:
        return self._executor_status

    async def autonomy(self) -> AutonomySetting:
        if self._autonomy is None:
            self._autonomy = await self._store.get_autonomy()
        if self._autonomy is None:
            return AutonomySetting(self._default_autonomy, "system", self._clock())
        return self._autonomy

    async def set_autonomy(self, mode: AutonomyMode, user: str) -> AutonomySetting:
        before = (await self.autonomy()).mode
        setting = await self._store.set_autonomy(mode, user, self._clock())
        self._autonomy = setting
        await self._audit.append(
            f"user:{user}", "autonomy.changed", {"from": before, "to": mode}, setting.updated_at
        )
        log.info("autonomy mode %s -> %s by %s", before, mode, user)
        return setting

    async def decide(
        self, approval_pk: int, decision: ApprovalDecision, reason: str, user: str
    ) -> ApprovalRow:
        now = self._clock()
        row = await self._store.decide_approval(approval_pk, decision, reason, user, now)
        await self._audit.append(
            f"user:{user}",
            "approval.decided",
            {
                "approval_id": format_id("APR", row.id),
                "action_id": format_id("ACT", row.action_pk),
                "incident_id": format_id("INC", row.incident_id),
                "decision": decision,
                "reason": reason,
            },
            now,
        )
        action = await self._store.get_action(row.action_pk)
        if action is None:
            return row
        what = _describe(action.action_id, action.params)
        if decision == "approve":
            await self._store.update_action(action.id, state="approved")
            await self._transition(
                row.incident_id, "REMEDIATING", f"{user} approved {what}: {reason}", kind="approved"
            )
            self._spawn(f"exec-{action.id}", self._execute(row.incident_id, action.id))
        else:
            await self._store.update_action(action.id, state="denied", finished_at=now)
            await self._transition(
                row.incident_id,
                "ESCALATED",
                f"{user} rejected {what}: {reason}; escalated to on-call",
                kind="rejected",
            )
        return row

    async def deploy(
        self, service: str, version: str, user: str, *, deployed_at: datetime | None = None
    ) -> DeploymentRecord:
        now = self._clock()
        params: dict[str, Any] = {"service": service, "version": version}
        if deployed_at is not None:
            deployed_at = min(deployed_at.astimezone(UTC), now).replace(microsecond=0)
            params["deployed_at"] = deployed_at.strftime("%Y-%m-%dT%H:%M:%SZ")
        proposal = Proposal("deploy", params, None, "operator")
        decision = self._engine.evaluate(proposal, await self._context(None, None, False))
        await self._audit_decision(f"user:{user}", proposal, decision, now)
        if decision.outcome == "deny":
            raise PolicyDenied(decision)
        key = f"OP:deploy:{service}:{version}:{int(now.timestamp() * 1000)}"
        action = await self._store.create_action(
            incident_id=None,
            plan_id=None,
            action_id="deploy",
            params=dict(decision.params),
            risk_tier=decision.tier,
            origin="operator",
            idempotency_key=key,
            state="approved",
            ts=now,
        )
        result = await self._run_ticket(None, action)
        if result.status == "failed":
            raise ExecutorError("execution_failed", result.error or "deploy failed")
        return await self._record_version(service, version, known_good=False, ts=deployed_at)

    # ---------- planning ----------
    async def plan(self, incident_id: int) -> None:
        lock = self._locks.setdefault(incident_id, asyncio.Lock())
        async with lock:
            await self._plan(incident_id)

    async def _plan(self, incident_id: int) -> None:
        if incident_id in self._planned_incidents:
            return
        detail = await self._repo.incident_detail(incident_id)
        if detail.state != "DIAGNOSED" or detail.rca_status != "CONCLUSIVE":
            return
        plans, _, _ = await self._repo.remediation_rows(incident_id)
        if plans:  # planned before (e.g. by a brain that has since restarted)
            return
        if not detail.hypotheses:
            return
        self._planned_incidents.add(incident_id)  # one plan per incident (Phase 6: next plans)
        top = min(detail.hypotheses, key=lambda h: int(h.get("rank") or 99))
        root = str(top.get("root_service") or "")
        category = str(top.get("category") or "unknown")
        security = any(bool(e.get("quarantined")) for e in detail.evidence)
        if security:
            await self._store.set_security_flag(incident_id, True)
        now = self._clock()
        await self._reconcile_deployments(now)
        target = rollback_target(await self._store.deployments(), root)
        cands = candidates(category, root, target)
        match = await self._kb_match(incident_id, detail, root)
        if match is not None:
            cands = _kb_boost(cands, match)
        await self._propose(incident_id, detail, top, cands)

    async def _kb_match(
        self, incident_id: int, detail: IncidentDetail, root: str
    ) -> KBMatch | None:
        """Look the incident up in the knowledge base; a match is stored as `kb` evidence (the
        incident detail's `kb_match`) and traced."""
        if self._kb is None:
            return None
        fp = fingerprint_from_detail(detail)
        self._fingerprints[incident_id] = fp
        try:
            match = await self._kb.best_match(fp)
        except Exception:  # the KB is advisory: never block remediation on it
            log.exception("INC-%04d: knowledge base lookup failed", incident_id)
            return None
        if match is None:
            return None
        label = kb_match_label(match)
        await self._repo.add_evidence(
            incident_id,
            [
                EvidenceDraft(
                    kind="kb",
                    source="kb",
                    summary=label,
                    payload=kb_match_out(match),
                    service=root or None,
                )
            ],
            captured_at=self._clock(),
        )
        await self._trace.emit(
            incident_id,
            TraceStep(
                agent="planner",
                step="kb_lookup",
                input_summary=f"fingerprint {root} {detail.category or ''}".strip(),
                output_summary=f"{label} (similarity {match.similarity:.2f})",
            ),
        )
        return match

    async def _propose(
        self,
        incident_id: int,
        detail: IncidentDetail,
        top: Mapping[str, Any],
        cands: Sequence[tuple[str, dict[str, Any], str]],
    ) -> None:
        """Evaluate `cands` in order; the first one the policy does not deny becomes the plan."""
        root = str(top.get("root_service") or "")
        category = str(top.get("category") or "unknown")
        confidence = top.get("final_confidence")
        conf = float(confidence) if isinstance(confidence, int | float) else None
        security = detail.security_flag or any(bool(e.get("quarantined")) for e in detail.evidence)
        now = self._clock()
        t0 = asyncio.get_running_loop().time()
        ctx = await self._context(incident_id, conf, security)
        if not cands:
            await self._transition(
                incident_id,
                "ESCALATED",
                f"no remediation candidate left for {root} {category}; escalated to on-call",
            )
            return
        chosen: tuple[Proposal, Decision, str] | None = None
        denied: list[tuple[Proposal, Decision, str]] = []
        for action_id, params, why in cands:
            proposal = Proposal(action_id, params, incident_id, "planner", _hyp_id(top))
            decision = self._engine.evaluate(proposal, ctx)
            await self._audit_decision("policy", proposal, decision, now, incident_id)
            if decision.outcome != "deny":
                chosen = (proposal, decision, why)
                break
            denied.append((proposal, decision, why))
        proposal, decision, why = chosen or denied[0]
        await self._trace.emit(
            incident_id,
            TraceStep(
                agent="planner",
                step="plan",
                input_summary=f"{root} {category} (confidence {conf if conf is not None else '-'})",
                output_summary=f"{_describe(decision.action_id, proposal.params)}: {why}",
                duration_ms=(asyncio.get_running_loop().time() - t0) * 1000,
            ),
        )
        await self._trace.emit(
            incident_id,
            TraceStep(
                agent="policy",
                step=f"decision:{decision.outcome}",
                input_summary=f"{decision.action_id} {decision.tier}, mode {ctx.autonomy_mode}",
                output_summary="; ".join(decision.reasons)[:500],
                ok=decision.outcome != "deny",
            ),
        )
        simulation = await self._simulate(incident_id, decision, now)
        steps = [
            {
                "action_id": decision.action_id,
                "params": dict(decision.params or proposal.params),
                "tier": decision.tier,
                "reason": why,
            }
        ]
        plan = await self._store.create_plan(
            incident_id,
            _hyp_id(top),
            steps,
            decision.tier,
            decision.outcome,
            list(decision.reasons),
            [{**c, "window_s": VERIFY_WINDOW_S} for c in DEFAULT_SUCCESS_CRITERIA],
            simulation.as_json() if simulation else None,
            now,
        )
        self.planned += 1
        plan_ref = format_id("PLAN", plan.id)
        what = _describe(decision.action_id, decision.params or proposal.params)
        await self._audit.append(
            "planner",
            "plan.created",
            {
                "plan_id": plan_ref,
                "incident_id": format_id("INC", incident_id),
                "action": decision.action_id,
                "params": dict(decision.params),
                "tier": decision.tier,
                "decision": decision.outcome,
            },
            now,
        )
        key = f"{format_id('INC', incident_id)}:{plan_ref}:0"
        if decision.outcome == "deny":
            await self._store.create_action(
                incident_id=incident_id,
                plan_id=plan.id,
                action_id=decision.action_id,
                params=dict(proposal.params),
                risk_tier=decision.tier,
                origin="planner",
                idempotency_key=key,
                state="denied",
                ts=now,
            )
            reasons = "; ".join(decision.reasons)
            if ctx.autonomy_mode == "off":
                await self._repo.add_timeline(
                    incident_id,
                    now,
                    "planned",
                    f"{plan_ref} recommends {what} (autonomy off: recommendation only)",
                    plan_ref,
                )
                await self._publish_incident(incident_id)
            else:
                await self._transition(
                    incident_id,
                    "ESCALATED",
                    f"{plan_ref}: no allowed action ({what} denied: {reasons}); "
                    "escalated to on-call",
                    ref=plan_ref,
                )
            return
        action = await self._store.create_action(
            incident_id=incident_id,
            plan_id=plan.id,
            action_id=decision.action_id,
            params=dict(decision.params),
            risk_tier=decision.tier,
            origin="planner",
            idempotency_key=key,
            state="approved" if decision.outcome == "auto" else "pending",
            ts=now,
        )
        if decision.outcome == "auto":
            await self._transition(
                incident_id,
                "REMEDIATING",
                f"{plan_ref}: {what} ({decision.tier}, automatic: {why})",
                kind="planned",
                ref=plan_ref,
            )
            await self._execute(incident_id, action.id)
            return
        card = self._card(detail, top, decision, why, simulation, security, ctx)
        approval = await self._store.create_approval(
            incident_id,
            action.id,
            card,
            now,
            now + timedelta(seconds=self._approval_ttl_s),
        )
        apr = format_id("APR", approval.id)
        await self._audit.append(
            "policy",
            "approval.requested",
            {
                "approval_id": apr,
                "action_id": format_id("ACT", action.id),
                "incident_id": format_id("INC", incident_id),
                "tier": decision.tier,
                "reasons": list(decision.reasons),
            },
            now,
        )
        await self._transition(
            incident_id,
            "AWAITING_APPROVAL",
            f"{plan_ref}: {what} needs approval ({decision.tier}; {'; '.join(decision.reasons)})",
            kind="approval_requested",
            ref=apr,
        )
        self._bus.publish("approval.requested", self._approval_json(approval))

    def _card(
        self,
        detail: IncidentDetail,
        top: Mapping[str, Any],
        decision: Decision,
        why: str,
        simulation: Simulation | None,
        security: bool,
        ctx: PolicyContext,
    ) -> dict[str, Any]:
        refs = [str(r) for r in top.get("evidence_ids") or []]
        verified = {
            str(c.get("evidence_id")): bool(c.get("verified"))
            for c in top.get("claims") or []
            if isinstance(c, Mapping)
        }
        by_id = {str(e.get("id")): e for e in detail.evidence}
        evidence = [
            {
                "id": ref,
                "summary": str(by_id[ref].get("summary", ""))[:300],
                "verified": verified.get(ref, True),
            }
            for ref in refs[:MAX_EVIDENCE_ON_CARD]
            if ref in by_id
        ]
        svc = _service_of(decision.params) or str(top.get("root_service") or "")
        blast = list(dict.fromkeys([svc, *detail.affected_services]))
        inverse = decision.reversible_by
        if decision.action_id == "rollback_deployment":
            current = ctx.current_versions.get(svc)
            rollback_plan = (
                f"redeploy {svc} {current}" if current else "redeploy the previous version"
            )
        elif inverse:
            rollback_plan = f"{inverse} {svc}".strip()
        else:
            rollback_plan = "not reversible; verification watches for regressions"
        explanation = str(top.get("explanation") or "")
        cited = ", ".join(refs[:3])
        return {
            "what": {"action_id": decision.action_id, "params": dict(decision.params)},
            "why": f"{explanation[:400]} ({cited})" if cited else explanation[:400],
            "reason": why,
            "evidence": evidence,
            "confidence": top.get("final_confidence"),
            "risk_tier": decision.tier,
            "blast_radius": blast,
            "expected_outcome": _EXPECTED.get(decision.action_id, "symptoms clear").format(svc=svc),
            "rollback_plan": rollback_plan,
            "simulation": simulation.as_json()
            if simulation
            else {"changes": [], "warnings": ["simulation unavailable"]},
            "security_flag": security,
            "policy_reasons": list(decision.reasons),
        }

    async def _simulate(
        self, incident_id: int, decision: Decision, now: datetime
    ) -> Simulation | None:
        if decision.outcome == "deny" or self._executor is None:
            return None
        ticket = issue(
            decision.action_id,
            dict(decision.params),
            format_id("INC", incident_id),
            f"SIM:{incident_id}:{decision.action_id}:{int(now.timestamp() * 1000)}",
            "planner",
            now,
            self._ticket_ttl_s,
        )
        try:
            sim = await self._executor.simulate(ticket)
        except ExecutorError as exc:
            log.warning("INC-%04d: simulate %s failed: %s", incident_id, decision.action_id, exc)
            return Simulation(decision.action_id, (), (f"simulation failed: {exc.code}",))
        await self._trace.emit(
            incident_id,
            TraceStep(
                agent="executor",
                step="simulate",
                input_summary=_describe(decision.action_id, decision.params),
                output_summary="; ".join(
                    f"{c.target} {c.field}: {c.before} -> {c.after}" for c in sim.changes
                )[:500]
                or "no changes",
            ),
        )
        return sim

    # ---------- execution ----------
    async def _execute(self, incident_id: int, action_pk: int) -> None:
        action = await self._store.get_action(action_pk)
        if action is None or action.state not in ("approved", "pending"):
            return
        detail = await self._repo.incident_detail(incident_id)
        root = _root_of(detail)
        pre = self._capture(action, root, detail)
        result = await self._run_ticket(incident_id, action)
        what = _describe(action.action_id, action.params)
        act = format_id("ACT", action.id)
        attempts = await self._store.bump_attempts(incident_id)
        if result.status == "failed":
            await self._transition(
                incident_id,
                "FAILED",
                f"{what} failed ({result.error or 'executor error'}); attempt {attempts}; "
                "escalated to on-call",
                ref=act,
            )
            return
        if action.action_id == "rollback_deployment":
            svc, ver = _service_of(action.params), action.params.get("target_version")
            if svc and isinstance(ver, str):
                await self._record_version(svc, ver, known_good=True)
        if action.action_id == "notify_oncall":  # nothing was fixed: a human takes over
            await self._transition(
                incident_id,
                "ESCALATED",
                f"no safe automatic fix: on-call notified ({act})",
                kind="escalated",
                ref=act,
            )
            return
        await self._transition(
            incident_id,
            "VERIFYING",
            f"{what} succeeded ({act}); verifying recovery",
            kind="executed",
            ref=act,
        )
        if pre is not None:
            await self._verify(incident_id, action, root, pre, attempts)

    def _capture(self, action: ActionRow, root: str, detail: IncidentDetail) -> PreAction | None:
        """Pre-action telemetry for the Verifier (None: no verifier, or nothing to verify)."""
        if self._verifier is None or self._verifications is None:
            return None
        if not needs_verification(action.action_id):
            return None
        target = _service_of(action.params) or root
        return self._verifier.capture(
            [s for s in (target, root) if s],
            self._clock(),
            incident_start=_parse_ts(detail.opened_at),
        )

    # ---------- verification (BUILD_PLAN 8.7) ----------
    async def _verify(
        self, incident_id: int, action: ActionRow, root: str, pre: PreAction, attempts: int
    ) -> None:
        verifier, store = self._verifier, self._verifications
        if verifier is None or store is None:
            return
        criteria = verifier.criteria_for(action.action_id, action.params, root, pre)
        now = self._clock()
        row = await store.start_verification(
            action.id,
            int(self._verify_window_s),
            criteria_json(criteria),
            pre_action_json(pre),
            now,
        )
        ver = format_id("VER", row.id)
        what = _describe(action.action_id, action.params)
        await self._repo.add_timeline(
            incident_id,
            now,
            "verifying",
            f"{ver}: watching {len(criteria)} criteria for {self._verify_window_s:.0f} s after "
            f"{what}: " + "; ".join(c.label for c in criteria)[:400],
            ver,
        )
        self._bus.publish("verification.update", verification_out(row))
        t0 = asyncio.get_running_loop().time()

        async def on_progress(progress: Mapping[str, Any]) -> None:
            self._progress[row.id] = dict(progress)
            self._bus.publish("verification.update", verification_out(row, progress))

        try:
            result = await verifier.verify(
                action.action_id,
                action.params,
                root,
                pre,
                window_s=self._verify_window_s,
                on_progress=on_progress,
            )
        finally:
            self._progress.pop(row.id, None)
        done = await store.finish_verification(row.id, result)
        self.verified += 1
        self._bus.publish("verification.update", verification_out(done))
        passed = sum(1 for c in result.criteria if c.passed)
        await self._trace.emit(
            incident_id,
            TraceStep(
                agent="verifier",
                step=f"verify:{action.action_id}",
                input_summary=f"{ver} {what}: {len(result.criteria)} criteria, "
                f"{self._verify_window_s:.0f} s window",
                output_summary=f"{result.outcome}: {passed}/{len(result.criteria)} passed; "
                f"{result.reason}"[:500],
                duration_ms=(asyncio.get_running_loop().time() - t0) * 1000,
                ok=result.outcome == "success",
            ),
        )
        await self._audit.append(
            "verifier",
            "verification.finished",
            {
                "verification_id": ver,
                "action_id": format_id("ACT", action.id),
                "incident_id": format_id("INC", incident_id),
                "outcome": result.outcome,
                "reason": result.reason[:500],
            },
            self._clock(),
        )
        await self._record_kb(incident_id, action, result)
        if result.outcome == "success":
            await self._transition(
                incident_id,
                "RESOLVED",
                f"{ver}: {what} verified, {passed}/{len(result.criteria)} criteria met",
                kind="verified",
                ref=ver,
            )
            return
        await self._transition(
            incident_id,
            "INVESTIGATING",
            f"{ver}: {what} {'made things worse' if result.outcome == 'worse' else 'did not fix'}"
            f" the incident ({result.reason}); attempt {attempts} of {self._max_attempts}",
            kind="verification_failed",
            ref=ver,
        )
        if result.outcome == "worse" and action.action_id in INVERSE_ACTIONS:
            current = await self._store.get_action(action.id) or action
            try:
                undo = await self._undo(current, f"{ver}: verification outcome worse", "planner")
                await self._run_undo(incident_id, current, undo)
            except (PolicyDenied, UndoConflict, LookupError) as exc:
                await self._repo.add_timeline(
                    incident_id,
                    self._clock(),
                    "verification_failed",
                    f"automatic undo of {what} not possible: {exc}",
                    ver,
                )
        await self._next_plan(incident_id, action, result, attempts)

    async def _record_kb(
        self, incident_id: int, action: ActionRow, result: VerificationResult
    ) -> None:
        if self._kb is None:
            return
        try:
            fp = self._fingerprints.get(incident_id)
            if fp is None:  # planned by an earlier brain process
                fp = fingerprint_from_detail(await self._repo.incident_detail(incident_id))
            await self._kb.record_outcome(
                fp,
                incident_id,
                action.action_id,
                result.outcome == "success",
                self._clock(),
            )
        except Exception:  # advisory; never block remediation on it
            log.exception("INC-%04d: knowledge base update failed", incident_id)

    async def _next_plan(
        self, incident_id: int, failed: ActionRow, result: VerificationResult, attempts: int
    ) -> None:
        """Re-diagnose with what the failed attempt taught us, then plan the next candidate."""
        detail = await self._repo.incident_detail(incident_id)
        if attempts >= self._max_attempts:
            await self._transition(
                incident_id,
                "ESCALATED",
                f"{attempts} remediation attempts did not resolve the incident; "
                "escalated to on-call",
            )
            return
        if not detail.hypotheses:
            await self._transition(
                incident_id, "ESCALATED", "no diagnosis to plan from; escalated to on-call"
            )
            return
        top = min(detail.hypotheses, key=lambda h: int(h.get("rank") or 99))
        root = str(top.get("root_service") or "")
        category = str(top.get("category") or "unknown")
        await self._reconcile_deployments(self._clock())
        deployments = await self._store.deployments()
        target = rollback_target(deployments, root)
        ledger, _ = await self._store.list_actions(incident_id=incident_id, limit=200)
        tried = {
            (a.action_id, _service_of(a.params))
            for a in ledger
            if a.undo_of is None and a.state in ("succeeded", "failed", "executing", "undone")
        }
        tried.add((failed.action_id, _service_of(failed.params)))
        cands = [
            c for c in candidates(category, root, target) if (c[0], _service_of(c[1])) not in tried
        ]
        active = next((d for d in deployments if d.service == root and d.status == "active"), None)
        suspect = target is not None and active is not None and not active.known_good
        if suspect and active is not None:
            # D-005: the deploy was too old for the recent-deploy heuristic, but an action that
            # should have helped did not, and the service still runs a version that is not
            # known-good: the deploy becomes the prime suspect.
            cands.sort(key=lambda c: c[0] != "rollback_deployment")
            age_min = (self._clock() - active.deployed_at).total_seconds() / 60
            note = (
                f"re-diagnosis: {_describe(failed.action_id, failed.params)} did not fix {root}; "
                f"{root} runs {active.version} (recorded {age_min:.0f} min ago, not known-good), "
                f"so the deploy is now the prime suspect: roll back to {target}"
            )
        else:
            nxt = _describe(cands[0][0], cands[0][1]) if cands else "none"
            note = (
                f"re-diagnosis: {_describe(failed.action_id, failed.params)} did not fix {root} "
                f"{category} ({result.outcome}); next candidate: {nxt}"
            )
        await self._trace.emit(
            incident_id,
            TraceStep(
                agent="diagnoser",
                step="re-diagnose",
                input_summary=f"{failed.action_id} -> {result.outcome}: {result.reason}"[:500],
                output_summary=note[:500],
            ),
        )
        await self._transition(incident_id, "DIAGNOSED", note, kind="diagnosed")
        detail = await self._repo.incident_detail(incident_id)
        await self._propose(incident_id, detail, top, cands)

    # ---------- undo ----------
    async def undo(self, action_pk: int, reason: str, user: str) -> ActionRow:
        """`RemediationService.undo` (POST /api/actions/{id}/undo)."""
        action = await self._store.get_action(action_pk)
        if action is None:
            raise LookupError(f"action {format_id('ACT', action_pk)} not found")
        undo = await self._undo(action, reason, "operator", user=user)
        self._spawn(f"undo-{undo.id}", self._run_undo(action.incident_id, action, undo))
        return undo

    async def _undo(
        self, action: ActionRow, reason: str, origin: str, *, user: str | None = None
    ) -> ActionRow:
        """Validate and record the inverse of `action` (not executed yet)."""
        inverse = INVERSE_ACTIONS.get(action.action_id)
        act = format_id("ACT", action.id)
        if inverse is None:
            raise UndoConflict(f"{act} ({action.action_id}) has no catalog inverse")
        if action.state != "succeeded":
            raise UndoConflict(f"{act} is {action.state}, only succeeded actions can be undone")
        rows, _ = await self._store.list_actions(incident_id=action.incident_id, limit=200)
        if any(r.undo_of == action.id and r.state != "failed" for r in rows):
            raise UndoConflict(f"{act} was already undone")
        params = {"service": _service_of(action.params)} if _service_of(action.params) else {}
        now = self._clock()
        proposal = Proposal(inverse, params, action.incident_id, "operator")
        decision = self._engine.evaluate(
            proposal, await self._context(action.incident_id, None, False)
        )
        actor = f"user:{user}" if user else "verifier"
        await self._audit_decision(actor, proposal, decision, now, action.incident_id)
        if decision.outcome == "deny":
            raise PolicyDenied(decision)
        return await self._store.create_action(
            incident_id=action.incident_id,
            plan_id=action.plan_id,
            action_id=inverse,
            params=dict(decision.params or params),
            risk_tier=decision.tier,
            origin="operator",
            idempotency_key=f"UNDO:{act}:{int(now.timestamp() * 1000)}",
            state="approved",
            ts=now,
            undo_of=action.id,
        )

    async def _run_undo(
        self, incident_id: int | None, original: ActionRow, undo: ActionRow
    ) -> None:
        result = await self._run_ticket(incident_id, undo)
        if result.status == "failed":
            return
        await self._store.update_action(original.id, state="undone")
        if incident_id is not None:
            await self._repo.add_timeline(
                incident_id,
                self._clock(),
                "undone",
                f"{format_id('ACT', original.id)} {_describe(original.action_id, original.params)}"
                f" undone by {format_id('ACT', undo.id)} "
                f"{_describe(undo.action_id, undo.params)}",
                format_id("ACT", undo.id),
            )
            await self._publish_incident(incident_id)

    async def _run_ticket(self, incident_id: int | None, action: ActionRow) -> ExecResult:
        """Sign, send and record one ledger action. Never raises for executor failures."""
        now = self._clock()
        ticket = issue(
            action.action_id,
            dict(action.params),
            format_id("INC", incident_id) if incident_id else None,
            action.idempotency_key,
            action.origin,
            now,
            self._ticket_ttl_s,
        )
        svc = _service_of(action.params)
        if svc:
            self._busy_services.add(svc)
        await self._store.update_action(
            action.id, state="executing", ticket_id=ticket.ticket_id, started_at=now
        )
        t0 = asyncio.get_running_loop().time()
        try:
            if self._executor is None:
                raise ExecutorError("disabled", "executor not configured (EXECUTOR_SHARED_SECRET)")
            result = await self._executor.execute(ticket)
        except ExecutorError as exc:
            result = ExecResult(
                ticket.ticket_id,
                ticket.idempotency_key,
                "failed",
                {},
                error=f"{exc.code}: {exc}",
            )
        finally:
            if svc:
                self._busy_services.discard(svc)
        ok = result.status in ("succeeded", "duplicate") and not result.error
        done = self._clock()
        payload: dict[str, Any] = dict(result.result)
        if result.error:
            payload["error"] = result.error
        if result.status == "duplicate":
            payload["duplicate"] = True
        row = await self._store.update_action(
            action.id,
            state="succeeded" if ok else "failed",
            finished_at=done,
            result=payload,
        )
        self.executed += 1
        await self._audit.append(
            "executor",
            "action.executed",
            {
                "action_id": format_id("ACT", action.id),
                "incident_id": format_id("INC", incident_id) if incident_id else None,
                "ticket_id": ticket.ticket_id,
                "idempotency_key": ticket.idempotency_key,
                "catalog_action": action.action_id,
                "params": dict(action.params),
                "status": "succeeded" if ok else "failed",
                "error": result.error,
            },
            done,
        )
        if incident_id is not None:
            await self._trace.emit(
                incident_id,
                TraceStep(
                    agent="executor",
                    step=f"execute:{action.action_id}",
                    input_summary=f"{ticket.ticket_id} "
                    f"{_describe(action.action_id, action.params)}",
                    output_summary=(result.error or str(dict(result.result)))[:500],
                    duration_ms=(asyncio.get_running_loop().time() - t0) * 1000,
                    ok=ok,
                ),
            )
        self._bus.publish("action.executed", self._action_json(row))
        log.info(
            "%s %s -> %s%s",
            format_id("ACT", action.id),
            _describe(action.action_id, action.params),
            "succeeded" if ok else "failed",
            f" ({result.error})" if result.error else "",
        )
        if not ok:
            return ExecResult(
                result.ticket_id,
                result.idempotency_key,
                "failed",
                result.result,
                result.started_at,
                result.finished_at,
                result.error or "failed",
            )
        return result

    # ---------- context, deployments ----------
    async def _context(
        self, incident_id: int | None, confidence: float | None, security: bool
    ) -> PolicyContext:
        now = self._clock()
        replicas: dict[str, int] = {}
        versions: dict[str, str] = {}
        for name in self._telemetry.services():
            snap = self._telemetry.latest(name)
            if snap is None:
                continue
            replicas[name] = snap.replicas
            if snap.version:
                versions[name] = snap.version
        return PolicyContext(
            autonomy_mode=(await self.autonomy()).mode,
            now=now,
            confidence=confidence,
            security_flag=security,
            attempts=await self._store.incident_attempts(incident_id) if incident_id else 0,
            managed_services=frozenset(s.name for s in self._catalog.app_services()),
            replicas=replicas,
            current_versions=versions,
            deployments=await self._store.deployments(),
            recent_actions=await self._store.recent_actions(
                now - timedelta(seconds=RECENT_ACTIONS_S)
            ),
        )

    async def _reconcile_deployments(self, now: datetime) -> None:
        """Seed the starting versions as known-good once, then record any version change seen on
        the running containers (e.g. `make chaos S3` deploys through Compose) as a deployment."""
        versions: dict[str, str] = {}
        managed = {s.name for s in self._catalog.app_services()}
        for name in managed:
            snap = self._telemetry.latest(name)
            if snap is not None and snap.version and snap.replicas > 0:
                versions[name] = snap.version
        if not versions:
            return
        await self._store.seed_deployments(
            versions, {s: f"{IMAGE_REPO}:{v}" for s, v in versions.items()}, now
        )
        current = await self._store.deployments()
        for service, version in versions.items():
            if service in self._busy_services:
                continue
            active = next(
                (d for d in current if d.service == service and d.status == "active"), None
            )
            if active is not None and active.version != version:
                await self._store.add_deployment(
                    service, version, f"{IMAGE_REPO}:{version}", now, known_good=False
                )
                await self._audit.append(
                    "system",
                    "deployment.observed",
                    {"service": service, "from": active.version, "to": version},
                    now,
                )
                log.info("deployment observed: %s %s -> %s", service, active.version, version)

    async def _record_version(
        self, service: str, version: str, *, known_good: bool, ts: datetime | None = None
    ) -> DeploymentRecord:
        now = ts or self._clock()
        record = await self._store.add_deployment(
            service, version, f"{IMAGE_REPO}:{version}", now, known_good=known_good
        )
        self._tracker.record_deploy(now, service, version)
        await self._audit.append(
            "executor",
            "deployment.recorded",
            {
                "deployment_id": format_id("DEP", record.id),
                "service": service,
                "version": version,
                "known_good": known_good,
            },
            now,
        )
        return record

    # ---------- housekeeping ----------
    async def tick(self, *, check_executor: bool = True) -> None:
        """One housekeeping pass: executor health, approval expiry, deployment reconciliation."""
        now = self._clock()
        if check_executor and self._executor is not None:
            status = await self._executor.health()
            if status != self._executor_status:
                log.info("executor status %s -> %s", self._executor_status, status)
            self._executor_status = status
        for approval in await self._store.expire_due(now):
            await self._expired(approval, now)
        await self._reconcile_deployments(now)

    async def _housekeeping(self) -> None:
        last_health = -EXECUTOR_HEALTH_EVERY_S
        loop = asyncio.get_running_loop()
        while True:
            try:
                due = loop.time() - last_health >= EXECUTOR_HEALTH_EVERY_S
                if due:
                    last_health = loop.time()
                await self.tick(check_executor=due)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = f"housekeeping: {type(exc).__name__}: {exc}"
                log.exception("remediation housekeeping failed")
            await asyncio.sleep(HOUSEKEEPING_S)

    async def _expired(self, approval: ApprovalRow, now: datetime) -> None:
        await self._store.update_action(approval.action_pk, state="denied", finished_at=now)
        apr = format_id("APR", approval.id)
        await self._audit.append(
            "system",
            "approval.expired",
            {"approval_id": apr, "incident_id": format_id("INC", approval.incident_id)},
            now,
        )
        await self._transition(
            approval.incident_id,
            "ESCALATED",
            f"{apr} expired after {self._approval_ttl_s} s without a decision: no action taken; "
            "escalated to on-call",
            kind="approval_expired",
            ref=apr,
        )

    # ---------- helpers ----------
    async def _audit_decision(
        self,
        actor: str,
        proposal: Proposal,
        decision: Decision,
        now: datetime,
        incident_id: int | None = None,
    ) -> None:
        await self._audit.append(
            actor,
            "policy.decision",
            {
                "incident_id": format_id("INC", incident_id) if incident_id else None,
                "action": proposal.action_id,
                "params": dict(proposal.params),
                "origin": proposal.origin,
                "outcome": decision.outcome,
                "tier": decision.tier,
                "reasons": list(decision.reasons),
                "security_event": decision.security_event,
            },
            now,
        )

    async def _transition(
        self,
        incident_id: int,
        to_state: str,
        message: str,
        *,
        kind: str | None = None,
        ref: str | None = None,
    ) -> None:
        now = self._clock()
        try:
            await self._repo.transition(
                incident_id, to_state, now, message[:500], kind=kind, ref=ref
            )
        except Exception as exc:  # e.g. the Monitor resolved it meanwhile
            log.warning("INC-%04d: %s -> %s skipped: %s", incident_id, kind, to_state, exc)
            await self._repo.add_timeline(incident_id, now, kind or "planned", message[:500], ref)
        await self._audit.append(
            "planner",
            "incident.transition",
            {
                "incident_id": format_id("INC", incident_id),
                "to": to_state,
                "message": message[:500],
            },
            now,
        )
        await self._publish_incident(incident_id)

    async def _publish_incident(self, incident_id: int) -> None:
        summary = await self._repo.incident_summary(incident_id)
        if summary is not None:
            self._bus.publish("incident.updated", summary.model_dump(mode="json"))


def _parse_ts(value: str | datetime | None) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _root_of(detail: IncidentDetail) -> str:
    if detail.hypotheses:
        top = min(detail.hypotheses, key=lambda h: int(h.get("rank") or 99))
        root = top.get("root_service")
        if isinstance(root, str) and root:
            return root
    return detail.root_service or ""


def _kb_boost(
    cands: list[tuple[str, dict[str, Any], str]], match: KBMatch
) -> list[tuple[str, dict[str, Any], str]]:
    """Move the action that resolved a similar incident to the front (success rate > 0.5)."""
    entry = match.entry
    rate = entry.success_rate
    if entry.resolution_action_id is None or rate is None or rate <= KB_BOOST_MIN_SUCCESS:
        return cands
    hit = [c for c in cands if c[0] == entry.resolution_action_id]
    if not hit:
        return cands
    first = hit[0]
    boosted = (first[0], first[1], f"{first[2]}; {kb_match_label(match)}")
    return [boosted, *(c for c in cands if c is not first)]


def _hyp_id(h: Mapping[str, Any]) -> int | None:
    raw = h.get("id")
    if isinstance(raw, str) and "-" in raw:
        with contextlib.suppress(ValueError):
            return int(raw.split("-", 1)[1])
    return None
