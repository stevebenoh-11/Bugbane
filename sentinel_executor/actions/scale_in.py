"""scale_in {service}: remove the newest extra replica (min 1)."""

from __future__ import annotations

from typing import Any, Final

from sentinel_executor.actions.base import (
    ActionContext,
    ActionSpec,
    Change,
    Preview,
    ServiceParams,
    require_containers,
)
from sentinel_executor.adapters.docker_adapter import ContainerRef
from sentinel_executor.errors import ActionRefused

MIN_REPLICAS: Final = 1


class Params(ServiceParams):
    pass


def _victim(service: str, refs: list[ContainerRef]) -> ContainerRef:
    if len(refs) <= MIN_REPLICAS:
        raise ActionRefused(
            f"{service} has {len(refs)} replica(s) (min {MIN_REPLICAS})",
            {"service": service, "replicas": len(refs), "min": MIN_REPLICAS},
        )
    return refs[-1]  # highest replica number, then newest (replica_sort_key)


async def simulate(ctx: ActionContext, params: Params) -> Preview:
    refs = await require_containers(ctx, params.service)
    victim = _victim(params.service, refs)
    await ctx.docker.inspect_managed(victim.id)
    return Preview(
        changes=[
            Change(params.service, "replicas", len(refs), len(refs) - 1),
            Change(victim.name, "state", victim.state, "removed"),
        ]
    )


async def run(ctx: ActionContext, params: Params) -> dict[str, Any]:
    refs = await require_containers(ctx, params.service)
    victim = _victim(params.service, refs)
    if victim.running:
        await ctx.docker.stop(victim.id)  # graceful stop before removal
    await ctx.docker.remove(victim.id)
    return {
        "container": victim.name,
        "replicas_before": len(refs),
        "replicas_after": len(refs) - 1,
    }


SPEC = ActionSpec(Params, simulate, run)
