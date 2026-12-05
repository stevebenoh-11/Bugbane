"""scale_out {service}: +1 replica cloned from the first running container (max 4, D-009).

The clone keeps the source's network aliases, so the service name resolves to every replica and
callers round-robin over them (D-008, BUILD_PLAN 8.1).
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
    wait_healthy_or_reason,
)
from sentinel_executor.adapters.docker_adapter import COMPOSE_NUMBER_LABEL, ContainerRef, labels_of
from sentinel_executor.errors import ActionFailed, ActionRefused

MAX_REPLICAS: Final = 4


class Params(ServiceParams):
    pass


def _plan(service: str, refs: list[ContainerRef]) -> tuple[ContainerRef, str, int]:
    if len(refs) >= MAX_REPLICAS:
        raise ActionRefused(
            f"{service} already has {len(refs)} replicas (max {MAX_REPLICAS})",
            {"service": service, "replicas": len(refs), "max": MAX_REPLICAS},
        )
    source = next((r for r in refs if r.running), None)
    if source is None:
        raise ActionFailed(f"no running {service} container to clone")
    taken = {r.name for r in refs}
    n = 1
    while f"sentinel-{service}-{n}" in taken:
        n += 1
    return source, f"sentinel-{service}-{n}", n


async def simulate(ctx: ActionContext, params: Params) -> Preview:
    refs = await require_containers(ctx, params.service)
    source, name, _ = _plan(params.service, refs)
    await ctx.docker.inspect_managed(source.id)
    return Preview(
        changes=[
            Change(params.service, "replicas", len(refs), len(refs) + 1),
            Change(name, "state", "absent", "running"),
        ]
    )


async def run(ctx: ActionContext, params: Params) -> dict[str, Any]:
    refs = await require_containers(ctx, params.service)
    source_ref, name, n = _plan(params.service, refs)
    source = await ctx.docker.inspect_managed(source_ref.id)
    overrides = {COMPOSE_NUMBER_LABEL: str(n)} if COMPOSE_NUMBER_LABEL in labels_of(source) else {}
    new_id = await ctx.docker.clone_container(
        source, name, label_overrides=overrides, keep_port_bindings=False
    )
    try:
        await ctx.docker.start(new_id)
        reason = await wait_healthy_or_reason(ctx, new_id)
    except ActionFailed as exc:
        reason = exc.message
    if reason is not None:
        await ctx.docker.remove(new_id)
        raise ActionFailed(f"new replica {name} is not healthy ({reason}); removed it")
    return {
        "container": name,
        "cloned_from": source_ref.name,
        "replicas_before": len(refs),
        "replicas_after": len(refs) + 1,
    }


SPEC = ActionSpec(Params, simulate, run)
