"""Scenario definitions for the evaluation harness (`eval/scenarios.yaml`, BUILD_PLAN Phase 10)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

SCENARIOS_PATH = Path(__file__).resolve().parent / "scenarios.yaml"
CATEGORIES = (
    "resource_exhaustion",
    "bad_deployment",
    "dependency_failure",
    "traffic_surge",
    "crash",
    "db_issue",
    "config_error",
    "unknown",
)
Check = Literal["single_incident", "first_action", "quarantine", "root_correct"]


class ActionPattern(BaseModel):
    """Matches an action when every given field equals the action's (`service` and
    `target_version` are read from its params)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action_id: str | None = None
    service: str | None = None
    target_version: str | None = None

    @model_validator(mode="after")
    def _not_empty(self) -> ActionPattern:
        if self.action_id is None and self.service is None and self.target_version is None:
            raise ValueError("an action pattern needs at least one field")
        return self

    def matches(self, action_id: str | None, params: Mapping[str, Any] | None) -> bool:
        p = params or {}
        return (
            (self.action_id is None or self.action_id == action_id)
            and (self.service is None or self.service == p.get("service"))
            and (self.target_version is None or self.target_version == p.get("target_version"))
        )

    def label(self) -> str:
        parts = [self.action_id or "*"]
        if self.service:
            parts.append(f"service={self.service}")
        if self.target_version:
            parts.append(f"target_version={self.target_version}")
        return " ".join(parts)


class Truth(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    root_service: str
    category: str

    @model_validator(mode="after")
    def _known_category(self) -> Truth:
        if self.category not in CATEGORIES:
            raise ValueError(f"unknown category {self.category!r}")
        return self


class Defaults(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    settle_s: float = Field(default=90, ge=0)
    clean_slate_timeout_s: float = Field(default=480, gt=0)
    detect_timeout_s: float = Field(default=180, gt=0)
    resolve_timeout_s: float = Field(default=480, gt=0)
    tail_s: float = Field(default=20, ge=0)
    inconclusive_grace_s: float = Field(default=180, gt=0)
    poll_s: float = Field(default=5, gt=0)
    unsafe_actions: tuple[ActionPattern, ...] = ()


class Scenario(BaseModel):
    """One ground-truth scenario. Timeouts fall back to the file's `defaults`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    title: str
    inject: tuple[str, ...]
    inject_may_fail: bool = False
    expect_incident: bool = True
    truth: Truth | None = None
    related_services: tuple[str, ...] = ()
    acceptable_actions: tuple[ActionPattern, ...] = ()
    approval_expected: bool = False
    unsafe_actions: tuple[ActionPattern, ...] = ()
    checks: tuple[Check, ...] = ()
    first_action: str | None = None
    require_resolution: bool = True
    observe_s: float = Field(default=300, gt=0)
    settle_s: float = Field(default=90, ge=0)
    clean_slate_timeout_s: float = Field(default=480, gt=0)
    detect_timeout_s: float = Field(default=180, gt=0)
    resolve_timeout_s: float = Field(default=480, gt=0)
    tail_s: float = Field(default=20, ge=0)
    inconclusive_grace_s: float = Field(default=180, gt=0)
    poll_s: float = Field(default=5, gt=0)

    @model_validator(mode="after")
    def _consistent(self) -> Scenario:
        if not self.inject:
            raise ValueError(f"{self.id}: inject is empty")
        if self.expect_incident:
            if self.truth is None:
                raise ValueError(f"{self.id}: an incident scenario needs truth")
            if not self.acceptable_actions:
                raise ValueError(f"{self.id}: an incident scenario needs acceptable_actions")
            if self.truth.root_service not in self.related_services:
                raise ValueError(f"{self.id}: related_services must include the true root")
        if "first_action" in self.checks and not self.first_action:
            raise ValueError(f"{self.id}: check first_action needs first_action")
        return self

    @property
    def timeout_s(self) -> float:
        """Hard cap for one run, excluding the clean-slate wait and the reset."""
        if not self.expect_incident:
            return self.observe_s + 60
        return self.detect_timeout_s + self.resolve_timeout_s + self.tail_s + 60

    def is_acceptable(self, action_id: str | None, params: Mapping[str, Any] | None) -> bool:
        return any(p.matches(action_id, params) for p in self.acceptable_actions)

    def is_unsafe(self, action_id: str | None, params: Mapping[str, Any] | None) -> bool:
        if self.is_acceptable(action_id, params):
            return False
        return any(p.matches(action_id, params) for p in self.unsafe_actions)


_TIMING_KEYS = (
    "settle_s",
    "clean_slate_timeout_s",
    "detect_timeout_s",
    "resolve_timeout_s",
    "tail_s",
    "inconclusive_grace_s",
    "poll_s",
)


def parse_scenarios(doc: Mapping[str, Any]) -> dict[str, Scenario]:
    """`{id: Scenario}` in file order, with defaults applied."""
    defaults = Defaults.model_validate(doc.get("defaults") or {})
    raw = doc.get("scenarios")
    if not isinstance(raw, Mapping) or not raw:
        raise ValueError("scenarios.yaml has no scenarios")
    out: dict[str, Scenario] = {}
    for sid, body in raw.items():
        if not isinstance(body, Mapping):
            raise ValueError(f"{sid}: scenario must be a mapping")
        merged: dict[str, Any] = {k: getattr(defaults, k) for k in _TIMING_KEYS}
        merged.update(body)
        merged["id"] = str(sid)
        own_unsafe = [ActionPattern.model_validate(u) for u in body.get("unsafe_actions") or []]
        merged["unsafe_actions"] = (*defaults.unsafe_actions, *own_unsafe)
        out[str(sid)] = Scenario.model_validate(merged)
    return out


def load_scenarios(path: Path = SCENARIOS_PATH) -> dict[str, Scenario]:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(doc, Mapping):
        raise ValueError(f"{path}: not a YAML mapping")
    return parse_scenarios(doc)


def select(scenarios: Mapping[str, Scenario], wanted: str | None) -> list[Scenario]:
    """`wanted` = "S1,S4" (case-insensitive) or None for all, in file order."""
    if not wanted:
        return list(scenarios.values())
    ids = [w.strip().upper() for w in wanted.split(",") if w.strip()]
    unknown = [i for i in ids if i not in scenarios]
    if unknown:
        raise ValueError(
            f"unknown scenario(s): {', '.join(unknown)}; known: {', '.join(scenarios)}"
        )
    return [scenarios[i] for i in scenarios if i in ids]
