"""increase_memory_limit {service}: +50% memory limit (capped at 1 GiB), live, no recreate.

MemorySwap is set equal to Memory (no swap), so an OOM stays an OOM.
"""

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
from sentinel_executor.adapters.docker_adapter import container_name
from sentinel_executor.errors import ActionRefused

CAP_BYTES: Final = 1024**3
GROWTH: Final = 1.5


class Params(ServiceParams):
    pass


def new_limit(current: int) -> int:
    return min(int(current * GROWTH), CAP_BYTES)


async def _targets(ctx: ActionContext, params: Params) -> list[tuple[str, str, int, int]]:
    """(id, name, before, after) per container; refuses when nothing can grow."""
    refs = await require_containers(ctx, params.service)
    targets: list[tuple[str, str, int, int]] = []
    for ref in refs:
        info = await ctx.docker.inspect_managed(ref.id)
        host = info.get("HostConfig") or {}
        current = int(host.get("Memory") or 0)
        if current <= 0:
            raise ActionRefused(
                f"{container_name(info)} has no memory limit to increase",
                {"container": container_name(info)},
            )
        if current >= CAP_BYTES:
            raise ActionRefused(
                f"{container_name(info)} memory limit is already at the {CAP_BYTES} byte cap",
                {"container": container_name(info), "memory_bytes": current, "cap": CAP_BYTES},
            )
        targets.append((ref.id, container_name(info), current, new_limit(current)))
    return targets


async def simulate(ctx: ActionContext, params: Params) -> Preview:
    targets = await _targets(ctx, params)
    return Preview(changes=[Change(n, "memory_limit_bytes", b, a) for _, n, b, a in targets])


async def run(ctx: ActionContext, params: Params) -> dict[str, Any]:
    targets = await _targets(ctx, params)
    out: list[dict[str, Any]] = []
    for cid, name, before, after in targets:
        await ctx.docker.update_memory(cid, after)
        out.append({"container": name, "memory_before_bytes": before, "memory_after_bytes": after})
    return {
        "containers": out,
        "memory_before_bytes": out[0]["memory_before_bytes"],
        "memory_after_bytes": out[0]["memory_after_bytes"],
        "cap_bytes": CAP_BYTES,
    }


SPEC = ActionSpec(Params, simulate, run)
