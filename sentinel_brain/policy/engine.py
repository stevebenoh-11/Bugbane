"""Rule-based Policy Engine (BUILD_PLAN 8.6): decides auto / approval / deny for one proposal.

Deterministic and side-effect free: everything it needs arrives in `PolicyContext`. Rules run in a
fixed order and the first failing rule denies; every rule that ran leaves a human-readable reason,
so the approval card and the audit log show exactly why. Operator requests are validated by the
same rules (except the attempts cap, which bounds autonomous retries) but need no approval.

Order:
 1. forbidden name (T3)                     -> deny, `policy_denial`
 2. not in the catalog (T3)                 -> deny, `unknown_action`
 3. action disabled (tier T3 in policy.yaml) -> deny, `policy_denial`
 4. params fail the action's Pydantic model -> deny, `policy_denial`
 5. operator-only action (deploy) from the planner -> deny, `policy_denial`
 6. target service not managed (blast-radius guard) -> deny, `policy_denial`
 7. rollback target not a known-good, older deployment record -> deny, `policy_denial`
 8. scale_out at max / scale_in at min replicas -> deny
 9. incident attempts >= max (planner, T1+)  -> deny
10. cooldown, 11. per-incident cap, 12. per-service rate limit -> deny
Then the outcome: operator -> auto; T0 -> auto; autonomy off -> deny (recommendation only);
quarantined telemetry in the incident (security flag) -> approval; suggest -> approval; auto:
T2 -> approval, T1 -> auto only at confidence >= gate, else approval.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from sentinel_brain.policy.catalog import InvalidParamsError, is_catalog_action, validate_params
from sentinel_brain.policy.catalog import target_service as catalog_target_service
from sentinel_brain.policy.config import ActionPolicy, PolicyConfig
from sentinel_brain.policy.model import (
    ActionState,
    Decision,
    Outcome,
    PolicyContext,
    PolicySecurityKind,
    Proposal,
    Tier,
)

# Ledger states that count towards caps and rate limits (a denied proposal never ran).
COUNTED_STATES: Final[frozenset[ActionState]] = frozenset(
    {"pending", "approved", "executing", "succeeded", "failed", "undone"}
)
# Ledger states that start a cooldown (the action ran or is about to).
COOLDOWN_STATES: Final[frozenset[ActionState]] = frozenset({"approved", "executing", "succeeded"})


class _Denied(Exception):
    def __init__(self, reason: str, security_event: PolicySecurityKind | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.security_event = security_event


class RulePolicyEngine:
    """`PolicyEngine` implementation driven by `config/policy.yaml`."""

    def __init__(self, config: PolicyConfig) -> None:
        self._config = config
        self._forbidden = frozenset(config.forbidden)

    @property
    def config(self) -> PolicyConfig:
        return self._config

    def tier_of(self, action_id: str) -> Tier:
        if is_catalog_action(action_id):
            return self._config.actions[action_id].tier
        return "T3"

    def evaluate(self, proposal: Proposal, ctx: PolicyContext) -> Decision:
        action_id = proposal.action_id
        if action_id in self._forbidden:
            return Decision(
                outcome="deny",
                tier="T3",
                action_id=action_id,
                params={},
                reasons=(f"{action_id} is a forbidden action (T3): never executed",),
                security_event="policy_denial",
            )
        if not is_catalog_action(action_id):
            return Decision(
                outcome="deny",
                tier="T3",
                action_id=action_id,
                params={},
                reasons=(f"{action_id!r} is not in the action catalog (T3): denied",),
                security_event="unknown_action",
            )
        rule = self._config.actions[action_id]
        tier = rule.tier
        if tier == "T3":
            return Decision(
                outcome="deny",
                tier="T3",
                action_id=action_id,
                params={},
                reasons=(f"{action_id} is disabled by policy (T3)",),
                security_event="policy_denial",
            )
        try:
            params = validate_params(action_id, proposal.params)
        except InvalidParamsError as exc:
            return Decision(
                outcome="deny",
                tier=tier,
                action_id=action_id,
                params={},
                reasons=(f"invalid params for {action_id}: " + "; ".join(exc.errors),),
                reversible_by=rule.reversible_by,
                security_event="policy_denial",
            )

        reasons: list[str] = [f"{action_id} is a catalog action (tier {tier}); params valid"]
        try:
            self._check_rules(proposal, ctx, rule, params, reasons)
        except _Denied as denied:
            return Decision(
                outcome="deny",
                tier=tier,
                action_id=action_id,
                params=params,
                reasons=(*reasons, denied.reason),
                reversible_by=rule.reversible_by,
                security_event=denied.security_event,
            )
        outcome, why = self._outcome(proposal, ctx, tier)
        return Decision(
            outcome=outcome,
            tier=tier,
            action_id=action_id,
            params=params,
            reasons=(*reasons, why),
            reversible_by=rule.reversible_by,
        )

    # ---------- deny rules ----------
    def _check_rules(
        self,
        proposal: Proposal,
        ctx: PolicyContext,
        rule: ActionPolicy,
        params: Mapping[str, Any],
        reasons: list[str],
    ) -> None:
        action_id = proposal.action_id
        if rule.operator_only:
            if proposal.origin != "operator":
                raise _Denied(
                    f"{action_id} is operator-only and cannot be proposed by the planner",
                    "policy_denial",
                )
            reasons.append(f"{action_id} requested by an operator")

        service = catalog_target_service(action_id, params)
        if service is not None:
            if service not in ctx.managed_services:
                raise _Denied(
                    f"{service} is not a managed service (sentinel.managed=true): "
                    "outside Sentinel's blast radius",
                    "policy_denial",
                )
            reasons.append(f"{service} is a managed service")

        if action_id == "rollback_deployment" and service is not None:
            self._check_rollback(service, str(params["target_version"]), ctx, reasons)
        if action_id in ("scale_out", "scale_in") and service is not None:
            self._check_scale(action_id, service, ctx, reasons)

        max_attempts = self._config.max_attempts_per_incident
        if proposal.origin == "planner" and rule.tier != "T0":
            if ctx.attempts >= max_attempts:
                raise _Denied(
                    f"incident already had {ctx.attempts} remediation attempt(s) "
                    f"(max {max_attempts}): escalate to a human"
                )
            reasons.append(f"attempt {ctx.attempts + 1} of {max_attempts}")

        self._check_cooldown(action_id, service, rule, ctx, reasons)
        self._check_incident_cap(proposal, rule, ctx, reasons)
        if service is not None:
            self._check_rate_limit(service, ctx, reasons)

    def _check_rollback(
        self, service: str, target: str, ctx: PolicyContext, reasons: list[str]
    ) -> None:
        current = ctx.current_versions.get(service)
        if current is None:
            raise _Denied(f"the running version of {service} is unknown", "policy_denial")
        if target == current:
            raise _Denied(f"{service} already runs {target}: nothing to roll back", "policy_denial")
        history = [d for d in ctx.deployments if d.service == service]
        matching = [d for d in history if d.version == target]
        if not matching:
            raise _Denied(
                f"{service} {target} is not a recorded deployment (rollback targets come only "
                "from deployment records)",
                "policy_denial",
            )
        known_good = [d for d in matching if d.known_good]
        if not known_good:
            raise _Denied(f"{service} {target} is not marked known_good", "policy_denial")
        active = [d for d in history if d.status == "active" and d.version == current]
        if not active:
            raise _Denied(f"no active deployment record for {service} {current}", "policy_denial")
        anchor = max(active, key=lambda d: d.deployed_at)
        if not any(d.deployed_at < anchor.deployed_at for d in known_good):
            raise _Denied(
                f"{service} {target} was not deployed before the current {current}: "
                "rollback only goes to an older known-good version",
                "policy_denial",
            )
        reasons.append(
            f"{service} {target} is a known-good deployment older than the running {current}"
        )

    def _check_scale(
        self, action_id: str, service: str, ctx: PolicyContext, reasons: list[str]
    ) -> None:
        limits = self._config.scale
        replicas = ctx.replicas.get(service)
        if replicas is None:
            raise _Denied(f"replica count of {service} is unknown")
        if action_id == "scale_out":
            if replicas >= limits.max_replicas:
                raise _Denied(
                    f"{service} already runs {replicas} replicas (max {limits.max_replicas})"
                )
            reasons.append(
                f"{service} {replicas} -> {replicas + 1} replicas (max {limits.max_replicas})"
            )
        else:
            if replicas <= limits.min_replicas:
                raise _Denied(
                    f"{service} already runs {replicas} replica(s) (min {limits.min_replicas})"
                )
            reasons.append(
                f"{service} {replicas} -> {replicas - 1} replicas (min {limits.min_replicas})"
            )

    def _check_cooldown(
        self,
        action_id: str,
        service: str | None,
        rule: ActionPolicy,
        ctx: PolicyContext,
        reasons: list[str],
    ) -> None:
        if rule.cooldown_s <= 0:
            return
        for ra in ctx.recent_actions:
            if ra.action_id != action_id or ra.service != service:
                continue
            if ra.state not in COOLDOWN_STATES:
                continue
            age = (ctx.now - ra.at).total_seconds()
            if age < rule.cooldown_s:
                target = f" on {service}" if service else ""
                raise _Denied(
                    f"{action_id}{target} ran {max(age, 0.0):.0f} s ago "
                    f"(cooldown {rule.cooldown_s:.0f} s)"
                )
        reasons.append(f"no {action_id} within the {rule.cooldown_s:.0f} s cooldown")

    def _check_incident_cap(
        self, proposal: Proposal, rule: ActionPolicy, ctx: PolicyContext, reasons: list[str]
    ) -> None:
        cap = rule.max_per_incident
        if cap is None or proposal.incident_id is None:
            return
        done = sum(
            1
            for ra in ctx.recent_actions
            if ra.action_id == proposal.action_id
            and ra.incident_id == proposal.incident_id
            and ra.state in COUNTED_STATES
        )
        if done >= cap:
            raise _Denied(
                f"{proposal.action_id} already used {done} time(s) on this incident (max {cap})"
            )
        reasons.append(f"{proposal.action_id} {done + 1} of {cap} on this incident")

    def _check_rate_limit(self, service: str, ctx: PolicyContext, reasons: list[str]) -> None:
        limit = self._config.rate_limit
        recent = sum(
            1
            for ra in ctx.recent_actions
            if ra.service == service
            and ra.state in COUNTED_STATES
            and (ctx.now - ra.at).total_seconds() < limit.window_s
        )
        if recent >= limit.max_actions:
            raise _Denied(
                f"rate limit: {recent} actions on {service} in the last "
                f"{limit.window_s:.0f} s (max {limit.max_actions})"
            )
        reasons.append(
            f"{service}: {recent} of {limit.max_actions} actions in {limit.window_s:.0f} s"
        )

    # ---------- outcome ----------
    def _outcome(self, proposal: Proposal, ctx: PolicyContext, tier: Tier) -> tuple[Outcome, str]:
        if proposal.origin == "operator":
            return "auto", "requested by an operator: runs without a further approval"
        if tier == "T0":
            return "auto", "T0: always automatic"
        if ctx.autonomy_mode == "off":
            return "deny", "autonomy off: recommendation only"
        if ctx.security_flag:  # checked first so the approval card names the reason (Phase 8)
            return "approval", "incident evidence contains quarantined telemetry: approval required"
        if ctx.autonomy_mode == "suggest":
            return "approval", "autonomy suggest: every action needs a human approval"
        if tier == "T2":
            return "approval", "T2: needs a human approval"
        gate = self._config.confidence_gate
        if ctx.confidence is None:
            return "approval", "no RCA confidence available: approval required"
        if not ctx.confidence >= gate:
            return "approval", f"confidence {ctx.confidence:.2f} below the {gate:.2f} gate"
        return "auto", f"T1 with confidence {ctx.confidence:.2f} >= {gate:.2f} gate"
