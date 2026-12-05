"""restart_service {service}: rolling restart of every managed container of the service."""

from __future__ import annotations

from typing import Any

from sentinel_executor.actions.base import (
    ActionContext,
    ActionSpec,
    Change,
    Preview,
    ServiceParams,
    require_containers,
    wait_healthy_or_reason,
)
from sentinel_executor.errors import ActionFailed


class Params(ServiceParams):
    pass


async def simulate(ctx: ActionContext, params: Params) -> Preview:
    refs = await require_containers(ctx, params.service)
    for ref in refs:
        await ctx.docker.inspect_managed(ref.id)
    return Preview(changes=[Change(r.name, "state", r.state, "restarted") for r in refs])


async def run(ctx: ActionContext, params: Params) -> dict[str, Any]:
    refs = await require_containers(ctx, params.service)
    for ref in refs:  # guard every target before touching any of them
        await ctx.docker.inspect_managed(ref.id)
    done: list[str] = []
    for ref in refs:
        await ctx.docker.restart(ref.id)
        reason = await wait_healthy_or_reason(ctx, ref.id)
        if reason is not None:
            raise ActionFailed(
                f"{ref.name} restarted but is not healthy: {reason}",
                {"containers": [*done, ref.name]},
            )
        done.append(ref.name)
    return {"containers": done}


SPEC = ActionSpec(Params, simulate, run)
