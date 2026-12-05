"""Action Catalog: one strict Pydantic params model per catalog action (BUILD_PLAN 8.6).

Params from the planner/LLM are untrusted; `validate_params` is the only way they become a plain,
normalized dict (defaults filled, unknown fields rejected). Service names and versions are matched
against narrow patterns so nothing shell- or path-like can reach the executor.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Final, Literal, TypeGuard

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sentinel_brain.policy.model import ACTION_NAMES, ActionName

SERVICE_PATTERN: Final = r"^[a-z][a-z0-9-]{0,31}$"
VERSION_PATTERN: Final = r"^[A-Za-z0-9._-]{1,32}$"

ServiceName = Annotated[str, Field(pattern=SERVICE_PATTERN)]
Version = Annotated[str, Field(pattern=VERSION_PATTERN)]


class CatalogError(ValueError):
    """Base class: the proposal does not fit the Action Catalog."""


class UnknownActionError(CatalogError):
    def __init__(self, action_id: str) -> None:
        super().__init__(f"unknown action {action_id!r}")
        self.action_id = action_id


class InvalidParamsError(CatalogError):
    """Params failed validation. `errors` holds one `"<field>: <message>"` line per problem."""

    def __init__(self, action_id: str, errors: tuple[str, ...]) -> None:
        super().__init__(f"invalid params for {action_id}: " + "; ".join(errors))
        self.action_id = action_id
        self.errors = errors


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ServiceParams(_Params):
    """restart_service, scale_out, scale_in, increase_memory_limit, isolate/unisolate_service."""

    service: ServiceName


class RollbackParams(_Params):
    service: ServiceName
    target_version: Version


class DeployParams(_Params):
    service: ServiceName
    version: Version
    # Backdated deploy time, UTC `...Z` (Chaos Lab S8, D-052); omitted = now.
    deployed_at: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class FlushCacheParams(_Params):
    pass


class NotifyParams(_Params):
    message: str = Field(min_length=1, max_length=500)
    severity: Literal["info", "warning", "critical"] = "warning"


CATALOG: Final[Mapping[ActionName, type[_Params]]] = {
    "restart_service": ServiceParams,
    "scale_out": ServiceParams,
    "scale_in": ServiceParams,
    "increase_memory_limit": ServiceParams,
    "isolate_service": ServiceParams,
    "unisolate_service": ServiceParams,
    "rollback_deployment": RollbackParams,
    "flush_cache": FlushCacheParams,
    "notify_oncall": NotifyParams,
    "deploy": DeployParams,
}
if set(CATALOG) != set(ACTION_NAMES):  # pragma: no cover - guards edits to the contract
    raise RuntimeError("catalog params models must cover ACTION_NAMES exactly")


def is_catalog_action(action_id: object) -> TypeGuard[ActionName]:
    return isinstance(action_id, str) and action_id in CATALOG


def _field_errors(exc: ValidationError) -> tuple[str, ...]:
    lines = []
    for err in exc.errors(include_url=False, include_input=False):
        loc = ".".join(str(part) for part in err["loc"]) or "params"
        lines.append(f"{loc}: {err['msg']}")
    return tuple(lines)


def validate_params(action_id: str, params: object) -> dict[str, Any]:
    """Validate `params` for `action_id`; return the normalized JSON-safe dict.

    Raises `UnknownActionError` (not in the catalog) or `InvalidParamsError` (field messages).
    """
    if not is_catalog_action(action_id):
        raise UnknownActionError(action_id)
    if not isinstance(params, Mapping):
        raise InvalidParamsError(action_id, ("params: must be an object",))
    try:
        model = CATALOG[action_id].model_validate(dict(params))
    except ValidationError as exc:
        raise InvalidParamsError(action_id, _field_errors(exc)) from exc
    # Unset optional fields (None) stay out of the ticket: params are exactly what was asked.
    return model.model_dump(mode="json", exclude_none=True)


def target_service(action_id: str, params: Mapping[str, Any]) -> str | None:
    """The service a (validated) action touches; None for flush_cache / notify_oncall."""
    if action_id in ("flush_cache", "notify_oncall"):
        return None
    service = params.get("service")
    return service if isinstance(service, str) else None
