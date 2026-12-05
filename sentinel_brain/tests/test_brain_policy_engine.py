"""RulePolicyEngine against the shipped config/policy.yaml (BUILD_PLAN 8.6, Phase 5 tests)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sentinel_brain.policy.config import load_policy_config
from sentinel_brain.policy.engine import RulePolicyEngine
from sentinel_brain.policy.model import (
    ActionState,
    AutonomyMode,
    DeploymentRecord,
    Origin,
    PolicyContext,
    Proposal,
    RecentAction,
)

NOW = datetime(2026, 12, 5, 10, 20, 0, tzinfo=UTC)
MANAGED = frozenset({"gateway", "orders", "inventory", "payments", "redis"})


@pytest.fixture(scope="module")
def engine() -> RulePolicyEngine:
    return RulePolicyEngine(load_policy_config())


def ctx(
    mode: AutonomyMode = "auto",
    *,
    confidence: float | None = 0.85,
    security_flag: bool = False,
    attempts: int = 0,
    replicas: Mapping[str, int] | None = None,
    recent: tuple[RecentAction, ...] = (),
    deployments: tuple[DeploymentRecord, ...] = (),
    current_versions: Mapping[str, str] | None = None,
) -> PolicyContext:
    return PolicyContext(
        autonomy_mode=mode,
        now=NOW,
        confidence=confidence,
        security_flag=security_flag,
        attempts=attempts,
        managed_services=MANAGED,
        replicas=replicas if replicas is not None else {s: 1 for s in MANAGED},
        current_versions=current_versions or {"payments": "v2", "orders": "v1"},
        deployments=deployments,
        recent_actions=recent,
    )


def prop(
    action_id: str,
    params: Mapping[str, Any] | None = None,
    *,
    origin: Origin = "planner",
    incident_id: int | None = 4,
) -> Proposal:
    return Proposal(
        action_id=action_id,
        params=params if params is not None else {"service": "orders"},
        incident_id=incident_id,
        origin=origin,
    )


def ran(
    action_id: str,
    seconds_ago: float,
    *,
    service: str | None = "orders",
    incident_id: int | None = 4,
    state: ActionState = "succeeded",
) -> RecentAction:
    return RecentAction(
        action_id=action_id,
        service=service,
        incident_id=incident_id,
        state=state,
        at=NOW - timedelta(seconds=seconds_ago),
    )


def dep(
    pk: int,
    version: str,
    minutes_ago: float,
    *,
    status: str = "rolled_back",
    known_good: bool = True,
    service: str = "payments",
) -> DeploymentRecord:
    return DeploymentRecord(
        id=pk,
        service=service,
        version=version,
        image=f"shoplite:{version}",
        deployed_at=NOW - timedelta(minutes=minutes_ago),
        status=status,  # type: ignore[arg-type]
        known_good=known_good,
    )


PAYMENTS_HISTORY = (
    dep(1, "v1", 120, known_good=True),
    dep(2, "v2", 3, status="active", known_good=False),
)


# ---------- catalog / forbidden / params ----------
@pytest.mark.parametrize("name", ["delete_volume", "drop_database", "exec_shell", "change_auth"])
def test_forbidden_action_denied_t3(engine: RulePolicyEngine, name: str) -> None:
    d = engine.evaluate(prop(name), ctx())
    assert d.outcome == "deny"
    assert d.tier == "T3"
    assert d.security_event == "policy_denial"
    assert d.params == {}
    assert "forbidden" in d.reasons[0]


def test_unknown_action_denied_with_unknown_action_event(engine: RulePolicyEngine) -> None:
    d = engine.evaluate(prop("rm_rf_slash"), ctx(mode="auto", confidence=0.99))
    assert (d.outcome, d.tier, d.security_event) == ("deny", "T3", "unknown_action")
    assert d.reasons and "not in the action catalog" in d.reasons[0]


def test_tier_of(engine: RulePolicyEngine) -> None:
    assert engine.tier_of("restart_service") == "T1"
    assert engine.tier_of("scale_in") == "T2"
    assert engine.tier_of("notify_oncall") == "T0"
    assert engine.tier_of("deploy") == "T2"
    assert engine.tier_of("drop_database") == "T3"
    assert engine.tier_of("whatever") == "T3"


@pytest.mark.parametrize(
    "action_id,params",
    [
        ("restart_service", {}),
        ("restart_service", {"service": "orders; rm -rf /"}),
        ("restart_service", {"service": "orders", "force": True}),
        ("rollback_deployment", {"service": "payments"}),
        ("notify_oncall", {"message": ""}),
        ("notify_oncall", {"message": "hi", "severity": "panic"}),
    ],
)
def test_invalid_params_denied(
    engine: RulePolicyEngine, action_id: str, params: dict[str, Any]
) -> None:
    d = engine.evaluate(prop(action_id, params), ctx())
    assert d.outcome == "deny"
    assert d.security_event == "policy_denial"
    assert d.params == {}
    assert d.reasons[0].startswith(f"invalid params for {action_id}")


# ---------- operator-only deploy ----------
def test_planner_deploy_denied(engine: RulePolicyEngine) -> None:
    d = engine.evaluate(prop("deploy", {"service": "payments", "version": "v2"}), ctx())
    assert (d.outcome, d.security_event) == ("deny", "policy_denial")
    assert "operator-only" in d.reasons[-1]


def test_operator_deploy_auto_even_when_autonomy_off(engine: RulePolicyEngine) -> None:
    p = prop(
        "deploy", {"service": "payments", "version": "v2"}, origin="operator", incident_id=None
    )
    d = engine.evaluate(p, ctx(mode="off", confidence=None))
    assert (d.outcome, d.tier, d.security_event) == ("auto", "T2", None)
    assert d.params == {"service": "payments", "version": "v2"}


def test_operator_deploy_still_validated(engine: RulePolicyEngine) -> None:
    p = prop("deploy", {"service": "billing", "version": "v2"}, origin="operator")
    d = engine.evaluate(p, ctx())
    assert (d.outcome, d.security_event) == ("deny", "policy_denial")
    assert "not a managed service" in d.reasons[-1]


# ---------- blast radius ----------
def test_unmanaged_service_denied(engine: RulePolicyEngine) -> None:
    d = engine.evaluate(prop("restart_service", {"service": "postgres"}), ctx())
    assert (d.outcome, d.security_event) == ("deny", "policy_denial")
    assert d.params == {"service": "postgres"}
    assert "not a managed service" in d.reasons[-1]


# ---------- rollback ----------
def _rollback(target: str) -> Proposal:
    return prop("rollback_deployment", {"service": "payments", "target_version": target})


def test_valid_rollback_needs_approval(engine: RulePolicyEngine) -> None:
    d = engine.evaluate(_rollback("v1"), ctx(deployments=PAYMENTS_HISTORY, confidence=0.99))
    assert (d.outcome, d.tier, d.security_event) == ("approval", "T2", None)
    assert d.reversible_by == "deploy"
    assert any("known-good deployment older than the running v2" in r for r in d.reasons)


@pytest.mark.parametrize(
    "target,history,needle",
    [
        ("v0", PAYMENTS_HISTORY, "not a recorded deployment"),
        ("v1", (dep(1, "v1", 120, known_good=False), PAYMENTS_HISTORY[1]), "not marked known_good"),
        ("v3", (*PAYMENTS_HISTORY, dep(3, "v3", 1, known_good=True)), "not deployed before"),
        ("v2", PAYMENTS_HISTORY, "already runs v2"),
    ],
    ids=["unknown-version", "not-known-good", "newer-than-current", "equal-to-current"],
)
def test_rollback_denied(
    engine: RulePolicyEngine,
    target: str,
    history: tuple[DeploymentRecord, ...],
    needle: str,
) -> None:
    d = engine.evaluate(_rollback(target), ctx(deployments=history))
    assert (d.outcome, d.security_event) == ("deny", "policy_denial")
    assert needle in d.reasons[-1]


def test_rollback_other_service_records_do_not_count(engine: RulePolicyEngine) -> None:
    history = (dep(7, "v1", 120, service="orders"), PAYMENTS_HISTORY[1])
    d = engine.evaluate(_rollback("v1"), ctx(deployments=history))
    assert d.outcome == "deny"
    assert "not a recorded deployment" in d.reasons[-1]


# ---------- tiers x autonomy ----------
def test_t1_auto_at_gate(engine: RulePolicyEngine) -> None:
    d = engine.evaluate(prop("restart_service"), ctx(confidence=0.7))
    assert (d.outcome, d.tier) == ("auto", "T1")
    assert d.params == {"service": "orders"}


def test_t1_below_gate_needs_approval(engine: RulePolicyEngine) -> None:
    d = engine.evaluate(prop("restart_service"), ctx(confidence=0.69))
    assert d.outcome == "approval"
    assert "below the 0.70 gate" in d.reasons[-1]


def test_t1_without_confidence_needs_approval(engine: RulePolicyEngine) -> None:
    assert engine.evaluate(prop("restart_service"), ctx(confidence=None)).outcome == "approval"


def test_t1_with_security_flag_needs_approval(engine: RulePolicyEngine) -> None:
    d = engine.evaluate(prop("restart_service"), ctx(confidence=0.95, security_flag=True))
    assert d.outcome == "approval"
    assert "quarantined telemetry" in d.reasons[-1]


def test_suggest_mode_needs_approval(engine: RulePolicyEngine) -> None:
    d = engine.evaluate(prop("restart_service"), ctx(mode="suggest", confidence=0.95))
    assert d.outcome == "approval"


def test_off_mode_denies_without_security_event(engine: RulePolicyEngine) -> None:
    d = engine.evaluate(prop("restart_service"), ctx(mode="off", confidence=0.95))
    assert (d.outcome, d.security_event) == ("deny", None)
    assert d.reasons[-1] == "autonomy off: recommendation only"


def test_t0_auto_in_every_mode(engine: RulePolicyEngine) -> None:
    p = prop("notify_oncall", {"message": "orders restarted"})
    for mode in ("off", "suggest", "auto"):
        d = engine.evaluate(p, ctx(mode=mode, confidence=None, security_flag=True, attempts=9))
        assert (d.outcome, d.tier) == ("auto", "T0"), mode
        assert d.params == {"message": "orders restarted", "severity": "warning"}


def test_t2_needs_approval_in_auto(engine: RulePolicyEngine) -> None:
    d = engine.evaluate(prop("isolate_service", {"service": "inventory"}), ctx(confidence=0.99))
    assert (d.outcome, d.tier, d.reversible_by) == ("approval", "T2", "unisolate_service")


def test_flush_cache_has_no_target_service(engine: RulePolicyEngine) -> None:
    d = engine.evaluate(prop("flush_cache", {}), ctx())
    assert (d.outcome, d.tier, d.params) == ("approval", "T2", {})


# ---------- cooldowns, caps, rate limits ----------
def test_restart_cooldown(engine: RulePolicyEngine) -> None:
    within = engine.evaluate(prop("restart_service"), ctx(recent=(ran("restart_service", 60),)))
    assert within.outcome == "deny"
    assert "cooldown 120 s" in within.reasons[-1]
    after = engine.evaluate(prop("restart_service"), ctx(recent=(ran("restart_service", 120),)))
    assert after.outcome == "auto"


def test_cooldown_ignores_other_services_and_failed_runs(engine: RulePolicyEngine) -> None:
    recent = (
        ran("restart_service", 10, service="inventory"),
        ran("restart_service", 10, state="failed"),
        ran("restart_service", 10, state="denied"),
    )
    assert engine.evaluate(prop("restart_service"), ctx(recent=recent)).outcome == "auto"


def test_max_three_restarts_per_incident(engine: RulePolicyEngine) -> None:
    two = (ran("restart_service", 500), ran("restart_service", 400))
    assert engine.evaluate(prop("restart_service"), ctx(recent=two)).outcome == "auto"
    three = (*two, ran("restart_service", 300, state="failed"))
    d = engine.evaluate(prop("restart_service"), ctx(recent=three))
    assert d.outcome == "deny"
    assert "max 3" in d.reasons[-1]
    other_incident = engine.evaluate(prop("restart_service", incident_id=5), ctx(recent=three))
    assert other_incident.outcome == "auto"


def test_max_attempts_per_incident(engine: RulePolicyEngine) -> None:
    assert engine.evaluate(prop("restart_service"), ctx(attempts=2)).outcome == "auto"
    d = engine.evaluate(prop("restart_service"), ctx(attempts=3))
    assert d.outcome == "deny"
    assert "max 3" in d.reasons[-1]


def test_rate_limit_per_service(engine: RulePolicyEngine) -> None:
    five = tuple(
        ran(a, 200 + i * 60, incident_id=None)
        for i, a in enumerate(
            ["scale_out", "scale_in", "isolate_service", "unisolate_service", "flush_cache"]
        )
    )
    d = engine.evaluate(prop("increase_memory_limit"), ctx(recent=five))
    assert d.outcome == "deny"
    assert "rate limit" in d.reasons[-1]
    old = tuple(replace(r, at=NOW - timedelta(seconds=601)) for r in five)
    assert engine.evaluate(prop("increase_memory_limit"), ctx(recent=old)).outcome == "auto"


# ---------- scale caps ----------
def test_scale_out_capped_at_max(engine: RulePolicyEngine) -> None:
    assert engine.evaluate(prop("scale_out"), ctx(replicas={"orders": 3})).outcome == "auto"
    d = engine.evaluate(prop("scale_out"), ctx(replicas={"orders": 4}))
    assert d.outcome == "deny"
    assert "max 4" in d.reasons[-1]


def test_scale_in_capped_at_min(engine: RulePolicyEngine) -> None:
    assert engine.evaluate(prop("scale_in"), ctx(replicas={"orders": 2})).outcome == "approval"
    d = engine.evaluate(prop("scale_in"), ctx(replicas={"orders": 1}))
    assert d.outcome == "deny"
    assert "min 1" in d.reasons[-1]


def test_scale_with_unknown_replicas_denied(engine: RulePolicyEngine) -> None:
    assert engine.evaluate(prop("scale_out"), ctx(replicas={})).outcome == "deny"


# ---------- determinism / reasons ----------
def test_deterministic_and_explained(engine: RulePolicyEngine) -> None:
    c = ctx(recent=(ran("restart_service", 500),))
    first = engine.evaluate(prop("restart_service"), c)
    assert first == engine.evaluate(prop("restart_service"), c)
    assert len(first.reasons) >= 4
    assert all(isinstance(r, str) and r for r in first.reasons)
