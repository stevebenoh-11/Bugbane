"""config/policy.yaml loader and the Action Catalog params models."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from sentinel_brain.policy.catalog import (
    InvalidParamsError,
    UnknownActionError,
    target_service,
    validate_params,
)
from sentinel_brain.policy.config import (
    PolicyConfigError,
    load_policy_config,
    parse_policy_config,
)
from sentinel_brain.policy.model import ACTION_NAMES
from sentinel_brain.settings import DEFAULT_POLICY_PATH


def _shipped() -> dict[str, Any]:
    raw: dict[str, Any] = yaml.safe_load(DEFAULT_POLICY_PATH.read_text(encoding="utf-8"))
    return raw


# ---------- loader ----------
def test_shipped_policy_matches_build_plan() -> None:
    cfg = load_policy_config()
    assert set(cfg.actions) == set(ACTION_NAMES)
    tiers = {name: rule.tier for name, rule in cfg.actions.items()}
    assert tiers == {
        "restart_service": "T1",
        "scale_out": "T1",
        "scale_in": "T2",
        "increase_memory_limit": "T1",
        "isolate_service": "T2",
        "unisolate_service": "T1",
        "rollback_deployment": "T2",
        "flush_cache": "T2",
        "notify_oncall": "T0",
        "deploy": "T2",
    }
    restart = cfg.actions["restart_service"]
    assert (restart.cooldown_s, restart.max_per_incident) == (120, 3)
    assert cfg.actions["deploy"].operator_only is True
    assert cfg.actions["scale_out"].reversible_by == "scale_in"
    assert cfg.confidence_gate == 0.7
    assert cfg.max_attempts_per_incident == 3
    assert (cfg.scale.min_replicas, cfg.scale.max_replicas) == (1, 4)
    assert {"delete_volume", "drop_database", "exec_shell", "change_auth"} <= set(cfg.forbidden)


def test_loader_rejects_unknown_action() -> None:
    raw = _shipped()
    raw["actions"]["exec_shell"] = {"tier": "T1"}
    with pytest.raises(PolicyConfigError, match="unknown action"):
        parse_policy_config(yaml.safe_dump(raw))


@pytest.mark.parametrize("tier", ["T4", "t1", "auto", 1])
def test_loader_rejects_bad_tier(tier: object) -> None:
    raw = _shipped()
    raw["actions"]["restart_service"]["tier"] = tier
    with pytest.raises(PolicyConfigError):
        parse_policy_config(yaml.safe_dump(raw))


def test_loader_rejects_missing_action_and_forbidden_clash() -> None:
    raw = _shipped()
    del raw["actions"]["flush_cache"]
    with pytest.raises(PolicyConfigError, match="missing catalog action"):
        parse_policy_config(yaml.safe_dump(raw))
    raw = _shipped()
    raw["forbidden"].append("restart_service")
    with pytest.raises(PolicyConfigError, match="forbidden lists catalog action"):
        parse_policy_config(yaml.safe_dump(raw))


def test_loader_rejects_unknown_keys_bad_reversible_and_bad_scale() -> None:
    raw = _shipped()
    raw["actions"]["restart_service"]["tierr"] = "T1"
    with pytest.raises(PolicyConfigError):
        parse_policy_config(yaml.safe_dump(raw))
    raw = _shipped()
    raw["actions"]["scale_out"]["reversible_by"] = "drop_database"
    with pytest.raises(PolicyConfigError):
        parse_policy_config(yaml.safe_dump(raw))
    raw = _shipped()
    raw["scale"] = {"min_replicas": 3, "max_replicas": 2}
    with pytest.raises(PolicyConfigError, match="max_replicas"):
        parse_policy_config(yaml.safe_dump(raw))


def test_loader_rejects_garbage(tmp_path: Path) -> None:
    with pytest.raises(PolicyConfigError):
        parse_policy_config("- just\n- a list\n")
    with pytest.raises(PolicyConfigError):
        parse_policy_config("actions: [unclosed\n")
    with pytest.raises(PolicyConfigError, match="cannot read"):
        load_policy_config(tmp_path / "missing.yaml")


def test_config_is_frozen() -> None:
    cfg = load_policy_config()
    with pytest.raises(ValueError, match="frozen"):
        cfg.confidence_gate = 0.1  # type: ignore[misc]


# ---------- catalog ----------
@pytest.mark.parametrize(
    "action_id,params,expected",
    [
        ("restart_service", {"service": "orders"}, {"service": "orders"}),
        ("scale_out", {"service": "inventory"}, {"service": "inventory"}),
        (
            "rollback_deployment",
            {"service": "payments", "target_version": "v1"},
            {"service": "payments", "target_version": "v1"},
        ),
        ("deploy", {"service": "payments", "version": "1.2.3-rc_1"}, None),
        ("flush_cache", {}, {}),
        ("notify_oncall", {"message": "hi"}, {"message": "hi", "severity": "warning"}),
        ("notify_oncall", {"message": "x", "severity": "critical"}, None),
    ],
)
def test_validate_params_ok(
    action_id: str, params: dict[str, Any], expected: dict[str, Any] | None
) -> None:
    assert validate_params(action_id, params) == (expected if expected is not None else params)


@pytest.mark.parametrize(
    "action_id,params,field",
    [
        ("restart_service", {}, "service"),
        ("restart_service", {"service": "Orders"}, "service"),
        ("restart_service", {"service": "a" * 33}, "service"),
        ("restart_service", {"service": "../etc"}, "service"),
        ("restart_service", {"service": 5}, "service"),
        ("restart_service", {"service": "orders", "cmd": "sh"}, "cmd"),
        (
            "rollback_deployment",
            {"service": "payments", "target_version": "v1;ls"},
            "target_version",
        ),
        ("deploy", {"service": "payments", "version": ""}, "version"),
        ("flush_cache", {"db": 1}, "db"),
        ("notify_oncall", {"message": "x" * 501}, "message"),
        ("notify_oncall", {"message": "x", "severity": "panic"}, "severity"),
    ],
)
def test_validate_params_rejects(action_id: str, params: dict[str, Any], field: str) -> None:
    with pytest.raises(InvalidParamsError) as info:
        validate_params(action_id, params)
    assert info.value.action_id == action_id
    assert any(line.startswith(f"{field}:") for line in info.value.errors), info.value.errors


def test_validate_params_rejects_non_mapping_and_unknown_action() -> None:
    with pytest.raises(InvalidParamsError):
        validate_params("restart_service", ["orders"])
    with pytest.raises(UnknownActionError):
        validate_params("exec_shell", {"cmd": "id"})


def test_target_service() -> None:
    assert target_service("restart_service", {"service": "orders"}) == "orders"
    assert target_service("rollback_deployment", {"service": "payments"}) == "payments"
    assert target_service("flush_cache", {}) is None
    assert target_service("notify_oncall", {"message": "x", "service": "orders"}) is None
