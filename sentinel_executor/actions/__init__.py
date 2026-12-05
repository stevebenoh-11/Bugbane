"""The action catalog (BUILD_PLAN 8.6): one module per action, nothing else can run."""

from __future__ import annotations

from types import MappingProxyType
from typing import Any, Final

from sentinel_executor.actions import (
    deploy,
    flush_cache,
    increase_memory_limit,
    isolate_service,
    notify_oncall,
    restart_service,
    rollback_deployment,
    scale_in,
    scale_out,
    unisolate_service,
)
from sentinel_executor.actions.base import ActionSpec

CATALOG: Final[MappingProxyType[str, ActionSpec[Any]]] = MappingProxyType(
    {
        "restart_service": restart_service.SPEC,
        "scale_out": scale_out.SPEC,
        "scale_in": scale_in.SPEC,
        "increase_memory_limit": increase_memory_limit.SPEC,
        "isolate_service": isolate_service.SPEC,
        "unisolate_service": unisolate_service.SPEC,
        "rollback_deployment": rollback_deployment.SPEC,
        "flush_cache": flush_cache.SPEC,
        "notify_oncall": notify_oncall.SPEC,
        "deploy": deploy.SPEC,
    }
)
