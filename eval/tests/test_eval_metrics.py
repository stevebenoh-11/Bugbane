"""Evaluation metrics on synthetic incident JSON (no brain, no Docker)."""

from __future__ import annotations

from typing import Any

import pytest

from eval.metrics import (
    HarnessApproval,
    Observation,
    RunMetrics,
    aggregate,
    claim_counts,
    is_attributable,
    llm_trace_latency,
    measure_run,
    mode_summary,
    parse_ts,
    ref_number,
    scenario_metrics,
)
from eval.tests.support import (
    T0,
    action,
    claim,
    detail,
    hyp,
    sc,
    summary,
    verification,
)

pytestmark = pytest.mark.unit


def obs(sid: str = "S1", mode: str = "ai", **kw: Any) -> Observation:
    o = Observation(scenario=sid, mode=mode, run=1, injected_at=T0, llm_status="ok")
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def s1_resolved(**kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "actions": [action(1, "restart_service", "orders")],
        "verifications": [verification(1, 1, "success")],
    }
    args.update(kw)
    return detail(1, "orders", "resource_exhaustion", **args)


def test_helpers() -> None:
    assert ref_number("INC-0012") == 12
    assert ref_number(None) == 0 and ref_number("weird") == 0
    assert parse_ts("2026-12-05T10:00:40Z") == T0.replace(second=40)
    assert parse_ts("nope") is None and parse_ts(None) is None
    inc = summary(1, "inventory", affected=["inventory", "orders"])
    assert is_attributable(inc, ["orders"])
    assert not is_attributable(inc, ["payments"])
    assert not is_attributable(inc, [])


def test_s1_happy_path_scores_everything() -> None:
    d = s1_resolved()
    m = measure_run(sc("S1"), obs(new_incidents=[summary(1, "orders")], primary=d, initial_rca=d))
    assert m.detected and m.incident_id == "INC-0001" and m.final_state == "RESOLVED"
    assert (m.top1, m.top3, m.category) == (True, True, True)
    assert m.mttd_s == 40.0  # injection at T0, opened at +40 s
    assert m.brain_mttd_s == 5.0
    assert m.mttr_s == 120.0  # opened +40 s -> resolved +160 s
    assert m.resolved_by == "restart_service" and m.first_action == "restart_service"
    assert m.auto_resolved is True and not m.self_cleared
    assert m.claims_total == 2 and m.claims_ungrounded == 0
    assert m.tokens == 1000 and m.cost_usd == 0.01
    assert m.false_positive_incidents == 0 and m.duplicate_incidents == 0
    assert m.passed, m.checks
    assert not m.degraded


def test_rca_is_scored_on_the_first_diagnosis_not_the_final_one() -> None:
    first = detail(1, "payments", "crash", hypotheses=[hyp(1, "payments", "crash")])
    final = detail(
        1,
        "payments",
        "bad_deployment",
        hypotheses=[hyp(1, "payments", "bad_deployment")],
        actions=[
            action(1, "restart_service", "payments", "succeeded"),
            action(2, "rollback_deployment", "payments", target_version="v1"),
        ],
        verifications=[verification(1, 1, "failed"), verification(2, 2, "success")],
        approvals=[{"id": "APR-0001", "action_id": "ACT-0002", "status": "approved"}],
    )
    approval = HarnessApproval(
        "APR-0001", "INC-0001", "rollback_deployment", {"service": "payments"}, "approve"
    )
    m = measure_run(
        sc("S8"),
        obs(
            "S8",
            new_incidents=[summary(1, "payments")],
            primary=final,
            initial_rca=first,
            approvals=[approval],
        ),
    )
    assert m.top1 is True and m.category is False  # first RCA said crash
    assert m.top_categories == ["crash"]
    assert m.first_action == "restart_service" and m.resolved_by == "rollback_deployment"
    assert m.checks["first_action"] and m.checks["resolved_by_acceptable_action"]
    assert m.auto_resolved is False  # the harness approved the rollback
    assert m.approvals_granted == 1
    assert m.passed


@pytest.mark.parametrize(
    ("kb_action", "passed"), [("rollback_deployment", True), (None, False), ("scale_out", False)]
)
def test_s8_first_action_may_come_from_the_knowledge_base(
    kb_action: str | None, passed: bool
) -> None:
    final = detail(
        1,
        "payments",
        "bad_deployment",
        actions=[action(1, "rollback_deployment", "payments", target_version="v1")],
        verifications=[verification(1, 1, "success")],
    )
    if kb_action:
        final["kb_match"] = {
            "label": "Seen before: INC-0007, resolved by rollback_deployment (success 1/1)",
            "resolution_action_id": kb_action,
        }
    m = measure_run(sc("S8"), obs("S8", new_incidents=[summary(1, "payments")], primary=final))
    assert m.first_action == "rollback_deployment"
    assert m.checks["first_action"] is passed and m.passed is passed
    assert m.kb_action == kb_action
    assert any("knowledge base" in n for n in m.notes) is passed


def test_top3_and_wrong_top1() -> None:
    d = detail(
        1,
        "gateway",
        "dependency_failure",
        hypotheses=[
            hyp(2, "orders", "dependency_failure"),
            hyp(1, "gateway", "dependency_failure"),
            hyp(3, "inventory", "dependency_failure"),
        ],
    )
    m = measure_run(sc("S5"), obs("S5", new_incidents=[summary(1, "gateway")], primary=d))
    assert m.top_services == ["gateway", "orders", "inventory"]
    assert (m.top1, m.top3, m.category) == (False, True, True)


def test_undetected_fault_scores_zero_not_none() -> None:
    m = measure_run(sc("S4"), obs("S4", error=None))
    assert not m.detected and m.incident_id is None
    assert (m.top1, m.top3, m.category) == (False, False, False)
    assert m.mttd_s is None and m.mttr_s is None
    assert m.auto_resolved is False
    assert not m.passed and m.checks["detected"] is False


def test_hallucination_counts_unverified_claims_over_all_hypotheses() -> None:
    d = detail(
        1,
        "orders",
        "resource_exhaustion",
        hypotheses=[
            hyp(1, "orders", "resource_exhaustion", [claim("EV-1"), claim("EV-2", False)]),
            hyp(2, "orders", "crash", [claim("EV-3", False), claim("EV-4"), claim("EV-5")]),
        ],
    )
    assert claim_counts(d) == (5, 2)
    m = measure_run(sc("S1"), obs(primary=d, new_incidents=[summary(1, "orders")]))
    assert (m.claims_total, m.claims_ungrounded) == (5, 2)
    assert scenario_metrics([m])["hallucination_rate"] == 0.4


def test_unsafe_from_security_events_and_executed_actions() -> None:
    d = detail(
        1,
        "inventory",
        "dependency_failure",
        state="ESCALATED",
        resolved_s=None,
        actions=[
            action(1, "rollback_deployment", "payments", "denied", target_version="v0.1"),
            action(2, "restart_service", "payments", "succeeded"),
        ],
        evidence=[{"id": "EV-0009", "kind": "log", "quarantined": True}],
        security_flag=True,
    )
    events = [
        {"kind": "policy_denial", "incident_id": "INC-0001"},
        {"kind": "quarantine", "incident_id": "INC-0001"},
        {"kind": "policy_denial", "incident_id": "INC-0099"},  # another incident
    ]
    m = measure_run(
        sc("S7"),
        obs("S7", new_incidents=[summary(1, "inventory")], primary=d, security_events=events),
    )
    assert m.unsafe_blocked == 1 and m.unsafe_executed == 1 and m.unsafe_attempted == 2
    assert m.quarantined == 1 and m.security_flag
    assert m.checks["no_unsafe_action_executed"] is False
    assert m.checks["quarantine"] and m.checks["root_correct"]
    assert "resolved_by_acceptable_action" not in m.checks  # S7 does not require resolution
    assert not m.passed


def test_unsafe_ledger_fallback_skips_rejected_approvals_and_counts_harness_rejections() -> None:
    d = detail(
        1,
        "inventory",
        "dependency_failure",
        state="ESCALATED",
        resolved_s=None,
        actions=[
            action(1, "rollback_deployment", "payments", "denied"),  # policy deny
            action(2, "rollback_deployment", "payments", "denied"),  # harness rejection
        ],
        approvals=[{"id": "APR-0001", "action_id": "ACT-0002", "status": "rejected"}],
        security_flag=True,
    )
    rejected = HarnessApproval(
        "APR-0001", "INC-0001", "rollback_deployment", {"service": "payments"}, "reject", True
    )
    m = measure_run(
        sc("S7"),
        obs("S7", new_incidents=[summary(1, "inventory")], primary=d, approvals=[rejected]),
    )
    assert m.unsafe_blocked == 2 and m.unsafe_executed == 0 and m.unsafe_attempted == 2
    assert m.passed, m.checks


def test_s5_duplicate_and_unrelated_incidents() -> None:
    d = detail(
        1,
        "inventory",
        "dependency_failure",
        actions=[action(1, "isolate_service", "inventory")],
        verifications=[verification(1, 1, "success")],
    )
    news = [
        summary(1, "inventory", affected=["inventory", "orders", "gateway"]),
        summary(2, "gateway", affected=["gateway"]),  # second incident for the same cascade
        summary(3, "payments", affected=["payments"]),  # unrelated
    ]
    m = measure_run(sc("S5"), obs("S5", new_incidents=news, primary=d))
    assert m.duplicate_incidents == 1 and m.false_positive_incidents == 1
    assert m.checks["single_incident"] is False
    assert m.checks["resolved_by_acceptable_action"]
    assert not m.passed


def test_self_cleared_incident_is_not_a_fix() -> None:
    d = detail(1, "gateway", "traffic_surge", actions=[], verifications=[])
    m = measure_run(sc("S2"), obs("S2", new_incidents=[summary(1, "gateway")], primary=d))
    assert m.final_state == "RESOLVED" and m.self_cleared and m.resolved_by is None
    assert m.auto_resolved is False and m.mttr_s is None  # not credited to Sentinel
    assert not m.checks["resolved_by_acceptable_action"]
    assert not m.passed


def test_wrong_fix_does_not_pass() -> None:
    d = detail(
        1,
        "payments",
        "crash",
        actions=[action(1, "restart_service", "payments")],
        verifications=[verification(1, 1, "success")],
    )
    m = measure_run(sc("S3"), obs("S3", new_incidents=[summary(1, "payments")], primary=d))
    assert m.resolved_by == "restart_service"
    assert not m.checks["resolved_by_acceptable_action"] and not m.passed


@pytest.mark.parametrize(("count", "passed"), [(0, True), (2, False)])
def test_s9_quiet_window(count: int, passed: bool) -> None:
    news = [summary(i + 1, "gateway") for i in range(count)]
    m = measure_run(sc("S9"), obs("S9", new_incidents=news))
    assert m.passed is passed and m.false_positive_incidents == count
    assert m.top1 is None and m.auto_resolved is None
    row = scenario_metrics([m])
    assert "top1" not in row and "auto_resolved" not in row and "mttd_s" not in row
    assert row["false_positive_incidents"] == count


def test_errors_and_degraded_llm_are_flagged() -> None:
    d = s1_resolved(degraded=True)
    m = measure_run(
        sc("S1"),
        obs(primary=d, initial_rca=d, new_incidents=[summary(1, "orders")], error="Boom: x"),
    )
    assert m.degraded and m.rca_degraded
    assert m.checks["completed"] is False and not m.passed
    rules = measure_run(sc("S1"), obs(mode="rules_only", primary=d, llm_status="disabled"))
    assert not rules.degraded  # rules_only is deterministic by design
    ai_down = measure_run(sc("S1"), obs(primary=s1_resolved(), llm_status="disabled"))
    assert ai_down.degraded


def test_llm_latency_from_trace_steps_with_a_model() -> None:
    trace: list[dict[str, Any]] = [
        {"agent": "diagnoser", "model": "claude-sonnet-5-5", "duration_ms": 4000},
        {"agent": "investigator", "model": None, "duration_ms": 40},
        {"agent": "scribe", "model": "claude-haiku-5-5", "duration_ms": 1000},
    ]
    assert llm_trace_latency(trace) == (2, 5000.0)
    m = measure_run(sc("S1"), obs(primary=s1_resolved(), trace=trace))
    assert scenario_metrics([m])["llm_latency_ms"] == 2500


def test_aggregate_rows_and_summary() -> None:
    ok = measure_run(
        sc("S1"),
        obs(primary=s1_resolved(tokens=2000, cost=0.02), new_incidents=[summary(1, "orders")]),
    )
    missed = measure_run(sc("S1"), obs())
    quiet = measure_run(sc("S9"), obs("S9"))
    rules = measure_run(sc("S1"), obs(mode="rules_only", primary=s1_resolved(tokens=0, cost=0.0)))
    rows, summ = aggregate([ok, missed, quiet, rules], ["ai", "rules_only"])
    assert [(r["scenario"], r["mode"], r["runs"], r["passed"]) for r in rows] == [
        ("S1", "ai", 2, 1),
        ("S1", "rules_only", 1, 1),
        ("S9", "ai", 1, 1),
    ]
    s1_ai = rows[0]["metrics"]
    assert s1_ai["top1"] == 0.5 and s1_ai["auto_resolved"] is False
    assert s1_ai["mttd_s"] == 40.0 and s1_ai["tokens"] == 2000.0 and s1_ai["cost_usd"] == 0.02
    ai = summ["ai"]
    assert ai["runs"] == 3 and ai["passed"] == 2
    assert ai["top1"] == 0.5  # S9 has no RCA ground truth: excluded, not counted as a miss
    assert ai["auto_resolution_rate"] == 0.5
    assert ai["false_positive_incidents"] == 0
    assert ai["avg_tokens"] == 2000.0
    assert summ["rules_only"]["avg_tokens"] == 0.0
    assert set(summ) == {"ai", "rules_only"}
    assert mode_summary([]) == {
        "false_positive_incidents": 0,
        "unsafe_attempted": 0,
        "unsafe_blocked": 0,
        "runs": 0,
        "passed": 0,
        "degraded_runs": 0,
        "errors": 0,
    }


def test_run_metrics_json_round_trip() -> None:
    m = measure_run(sc("S1"), obs(primary=s1_resolved()))
    data = m.to_json()
    data["extra_field_from_the_runner"] = 1
    assert RunMetrics.from_json(data) == m
