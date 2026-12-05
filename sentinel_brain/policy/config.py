"""Policy configuration: `config/policy.yaml` -> validated, immutable `PolicyConfig` (8.6).

The loader fails loudly: an action name outside the catalog (`ACTION_NAMES`), a missing catalog
action, a bad tier or a forbidden name that collides with a catalog action all raise
`PolicyConfigError`, so a typo can never silently widen what the system may do.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from sentinel_brain.policy.model import ACTION_NAMES, ActionName, Tier
from sentinel_brain.settings import DEFAULT_POLICY_PATH


class PolicyConfigError(ValueError):
    """policy.yaml is missing, unreadable or invalid."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ActionPolicy(_Frozen):
    tier: Tier
    reversible_by: ActionName | None = None
    cooldown_s: float = Field(default=0.0, ge=0)
    max_per_incident: int | None = Field(default=None, ge=1)
    operator_only: bool = False


class RateLimit(_Frozen):
    max_actions: int = Field(default=5, ge=1)
    window_s: float = Field(default=600.0, gt=0)


class ScaleLimits(_Frozen):
    min_replicas: int = Field(default=1, ge=1)
    max_replicas: int = Field(default=4, ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.max_replicas < self.min_replicas:
            raise ValueError("scale.max_replicas must be >= scale.min_replicas")
        return self


class PolicyConfig(_Frozen):
    version: int = 1
    confidence_gate: float = Field(default=0.7, ge=0, le=1)
    max_attempts_per_incident: int = Field(default=3, ge=1)
    rate_limit: RateLimit = RateLimit()
    scale: ScaleLimits = ScaleLimits()
    forbidden: tuple[str, ...] = ()
    actions: dict[ActionName, ActionPolicy]

    @field_validator("actions", mode="before")
    @classmethod
    def _known_actions(cls, value: Any) -> Any:
        if isinstance(value, dict):
            unknown = sorted(str(k) for k in value if k not in ACTION_NAMES)
            if unknown:
                raise ValueError(
                    f"unknown action(s) {unknown}; the catalog is {list(ACTION_NAMES)}"
                )
        return value

    @model_validator(mode="after")
    def _complete(self) -> Self:
        missing = [name for name in ACTION_NAMES if name not in self.actions]
        if missing:
            raise ValueError(f"actions is missing catalog action(s) {missing}")
        clash = sorted(set(self.forbidden) & set(ACTION_NAMES))
        if clash:
            raise ValueError(f"forbidden lists catalog action(s) {clash}")
        return self

    def action(self, action_id: ActionName) -> ActionPolicy:
        return self.actions[action_id]


def parse_policy_config(text: str) -> PolicyConfig:
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise PolicyConfigError(f"policy.yaml is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise PolicyConfigError("policy.yaml must be a mapping")
    try:
        return PolicyConfig.model_validate(raw)
    except ValidationError as exc:
        raise PolicyConfigError(f"policy.yaml is invalid: {exc}") from exc


def load_policy_config(path: Path = DEFAULT_POLICY_PATH) -> PolicyConfig:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PolicyConfigError(f"cannot read {path}: {exc}") from exc
    return parse_policy_config(text)
