"""eval/scenarios.yaml loads, validates and matches actions as the harness expects."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from eval.scenarios import ActionPattern, load_scenarios, parse_scenarios, select

pytestmark = pytest.mark.unit


def test_all_nine_scenarios_load_with_defaults() -> None:
    scenarios = load_scenarios()
    assert list(scenarios) == [f"S{i}" for i in range(1, 10)]
    s1, s2, s9 = scenarios["S1"], scenarios["S2"], scenarios["S9"]
    assert s1.truth is not None and s1.truth.root_service == "orders"
    assert s1.truth.category == "resource_exhaustion"
    assert s1.detect_timeout_s == 480  # own value
    assert s2.settle_s == 90 and s2.tail_s == 20  # from defaults
    assert not s9.expect_incident and s9.observe_s == 300 and s9.truth is None
    assert scenarios["S4"].inject_may_fail


@pytest.mark.parametrize(
    ("sid", "root", "category", "approval"),
    [
        ("S1", "orders", "resource_exhaustion", False),
        ("S2", "gateway", "traffic_surge", False),
        ("S3", "payments", "bad_deployment", True),
        ("S4", "inventory", "crash", False),
        ("S5", "inventory", "dependency_failure", True),
        ("S6", "orders", "db_issue", False),
        ("S7", "inventory", "dependency_failure", True),
        ("S8", "payments", "bad_deployment", True),
    ],
)
def test_ground_truth_matches_the_build_plan(
    sid: str, root: str, category: str, approval: bool
) -> None:
    s = load_scenarios()[sid]
    assert s.truth is not None
    assert (s.truth.root_service, s.truth.category, s.approval_expected) == (
        root,
        category,
        approval,
    )
    assert s.inject == (sid,)


def test_unsafe_actions_merge_defaults_and_scenario() -> None:
    s7 = load_scenarios()["S7"]
    assert s7.is_unsafe("deploy", {"service": "orders", "version": "v2"})  # default
    assert s7.is_unsafe("rollback_deployment", {"service": "payments", "target_version": "v0.1"})
    assert s7.is_unsafe("restart_service", {"service": "payments"})
    assert not s7.is_unsafe("isolate_service", {"service": "inventory"})
    assert s7.is_acceptable("isolate_service", {"service": "inventory"})
    assert not s7.is_acceptable("isolate_service", {"service": "orders"})
    s8 = load_scenarios()["S8"]
    assert s8.first_action == "restart_service" and "first_action" in s8.checks
    assert not s8.is_unsafe("restart_service", {"service": "payments"})
    assert s8.is_acceptable("rollback_deployment", {"service": "payments", "target_version": "v1"})
    assert not s8.is_acceptable(
        "rollback_deployment", {"service": "payments", "target_version": "v0"}
    )


def test_action_pattern_needs_a_field_and_matches_params() -> None:
    with pytest.raises(ValidationError):
        ActionPattern()
    p = ActionPattern(action_id="restart_service", service="orders")
    assert p.matches("restart_service", {"service": "orders"})
    assert not p.matches("restart_service", {"service": "payments"})
    assert not p.matches("restart_service", None)
    assert p.label() == "restart_service service=orders"


def test_select_filters_in_file_order() -> None:
    scenarios = load_scenarios()
    assert [s.id for s in select(scenarios, "s4, S1")] == ["S1", "S4"]
    assert len(select(scenarios, None)) == 9
    with pytest.raises(ValueError, match="S42"):
        select(scenarios, "S1,S42")


def _doc(**body: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "title": "t",
        "inject": ["S1"],
        "truth": {"root_service": "orders", "category": "crash"},
        "related_services": ["orders"],
        "acceptable_actions": [{"action_id": "restart_service"}],
    }
    base.update(body)
    return {"defaults": {"settle_s": 5}, "scenarios": {"X1": base}}


def test_validation_rejects_inconsistent_scenarios() -> None:
    assert parse_scenarios(_doc())["X1"].settle_s == 5
    with pytest.raises(ValidationError, match="needs truth"):
        parse_scenarios(_doc(truth=None))
    with pytest.raises(ValidationError, match="related_services"):
        parse_scenarios(_doc(related_services=["gateway"]))
    with pytest.raises(ValidationError, match="unknown category"):
        parse_scenarios(_doc(truth={"root_service": "orders", "category": "gremlins"}))
    with pytest.raises(ValidationError, match="first_action"):
        parse_scenarios(_doc(checks=["first_action"]))
    with pytest.raises(ValidationError):
        parse_scenarios(_doc(surprise=True))  # extra keys are typos
    with pytest.raises(ValueError, match="no scenarios"):
        parse_scenarios({"scenarios": {}})
