"""Shared types for catalog actions: context, params, simulated changes, registry entry."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from sentinel_executor.adapters.docker_adapter import ContainerRef, DockerAdapter
from sentinel_executor.adapters.redis_client import RedisClient
from sentinel_executor.errors import ActionFailed
from sentinel_executor.settings import ExecutorSettings

ServiceName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")]
Version = Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,32}$")]
# UTC timestamp, second precision (`2026-12-05T10:15:30Z`): the `sentinel.deployed_at` label.
Timestamp = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")]


class ActionParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ServiceParams(ActionParams):
    service: ServiceName


@dataclass(slots=True)
class ActionContext:
    docker: DockerAdapter
    admin_http: httpx.AsyncClient  # ShopLite admin API
    redis: RedisClient
    settings: ExecutorSettings
    now: Callable[[], datetime]
    health_poll_s: float = 1.0


@dataclass(frozen=True, slots=True)
class Change:
    target: str
    field: str
    before: Any
    after: Any

    def as_json(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "field": self.field,
            "before": self.before,
            "after": self.after,
        }


@dataclass(slots=True)
class Preview:
    """What an action would change (dry run). Warnings explain what could not be inspected."""

    changes: list[Change] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ActionSpec[P: ActionParams]:
    params_model: type[P]
    simulate: Callable[[ActionContext, P], Awaitable[Preview]]
    run: Callable[[ActionContext, P], Awaitable[dict[str, Any]]]


async def require_containers(ctx: ActionContext, service: str) -> list[ContainerRef]:
    """Managed containers of the service; refuses unmanaged services, fails when none exist."""
    refs = await ctx.docker.managed_containers(service)
    if not refs:
        raise ActionFailed(f"no container found for service {service!r}")
    return refs


async def wait_healthy_or_reason(ctx: ActionContext, ref: str) -> str | None:
    return await ctx.docker.wait_healthy(ref, ctx.settings.health_wait_s, ctx.health_poll_s)
