"""Recreate every managed container of a service on another image version (deploy, rollback).

Per container: stop old -> rename old to `<name>-old-<ts>` -> create the clone with the original
name, new image and `sentinel.version` label (everything else copied, D-009) -> start -> wait
healthy. Old containers are removed only after every new one is healthy. If any new container
fails, every swap done so far is undone (new removed, old renamed back and started): no half-state.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from sentinel_executor.actions.base import (
    ActionContext,
    Change,
    Preview,
    require_containers,
    wait_healthy_or_reason,
)
from sentinel_executor.adapters.docker_adapter import (
    DEPLOYED_AT_LABEL,
    VERSION_LABEL,
    container_name,
    labels_of,
)
from sentinel_executor.errors import ActionFailed


@dataclass(slots=True)
class _Swap:
    name: str
    old_id: str
    old_name: str
    was_running: bool
    stopped: bool = False
    renamed: bool = False
    new_id: str | None = None


def image_for(ctx: ActionContext, version: str) -> str:
    return f"{ctx.settings.shoplite_image}:{version}"


async def preview(ctx: ActionContext, service: str, version: str) -> Preview:
    image = image_for(ctx, version)
    refs = await require_containers(ctx, service)
    out = Preview()
    if not await ctx.docker.image_exists(image):
        out.warnings.append(f"image {image} does not exist locally; execution would fail")
    for ref in refs:
        info = await ctx.docker.inspect_managed(ref.id)
        name = container_name(info)
        out.changes.append(Change(name, "image", (info.get("Config") or {}).get("Image"), image))
        out.changes.append(Change(name, VERSION_LABEL, labels_of(info).get(VERSION_LABEL), version))
    return out


async def recreate(
    ctx: ActionContext, service: str, version: str, *, deployed_at: str | None = None
) -> dict[str, Any]:
    image = image_for(ctx, version)
    # Clones copy every label; a stale deploy time must not survive a redeploy or rollback.
    stamp = deployed_at or ctx.now().strftime("%Y-%m-%dT%H:%M:%SZ")
    labels = {VERSION_LABEL: version, DEPLOYED_AT_LABEL: stamp}
    if not await ctx.docker.image_exists(image):
        raise ActionFailed(f"image {image} does not exist locally; nothing changed")
    refs = await require_containers(ctx, service)
    infos = [await ctx.docker.inspect_managed(ref.id) for ref in refs]
    previous = sorted({labels_of(i).get(VERSION_LABEL, "unknown") for i in infos})
    ts = int(ctx.now().timestamp())
    swaps: list[_Swap] = []
    for info in infos:
        name = container_name(info)
        swap = _Swap(
            name=name,
            old_id=str(info["Id"]),
            old_name=f"{name}-old-{ts}",
            was_running=bool((info.get("State") or {}).get("Running")),
        )
        swaps.append(swap)
        reason = await _swap_one(ctx, info, swap, image, labels)
        if reason is not None:
            restore_errors = await _undo(ctx, swaps)
            message = f"{name} on {image} failed: {reason}; restored previous containers"
            if restore_errors:
                message += f" (restore problems: {'; '.join(restore_errors)})"
            raise ActionFailed(
                message,
                {"service": service, "version": version, "restored": [s.name for s in swaps]},
            )
    cleanup_errors: list[str] = []
    for swap in swaps:
        try:
            await ctx.docker.remove(swap.old_id)
        except ActionFailed as exc:
            cleanup_errors.append(f"{swap.old_name}: {exc.message}")
    result: dict[str, Any] = {
        "service": service,
        "image": image,
        "version": version,
        "previous_versions": previous,
        "containers": [s.name for s in swaps],
    }
    if cleanup_errors:
        result["cleanup_errors"] = cleanup_errors
    return result


async def _swap_one(
    ctx: ActionContext, info: dict[str, Any], swap: _Swap, image: str, labels: dict[str, str]
) -> str | None:
    """Replace one container; returns None on success or the failure reason."""
    try:
        if swap.was_running:
            await ctx.docker.stop(swap.old_id)
        swap.stopped = True
        await ctx.docker.rename(swap.old_id, swap.old_name)
        swap.renamed = True
        swap.new_id = await ctx.docker.clone_container(
            info, swap.name, image=image, label_overrides=labels
        )
        await ctx.docker.start(swap.new_id)
        return await wait_healthy_or_reason(ctx, swap.new_id)
    except ActionFailed as exc:
        return exc.message
    except Exception as exc:  # anything else must still be undone, never left half-done
        return f"unexpected {type(exc).__name__}"


async def _undo(ctx: ActionContext, swaps: list[_Swap]) -> list[str]:
    errors: list[str] = []
    docker = ctx.docker
    for swap in reversed(swaps):
        steps: list[tuple[str, Callable[[], Awaitable[None]]]] = []
        if swap.new_id is not None:
            steps.append(("remove new", partial(docker.remove, swap.new_id)))
        if swap.renamed:
            steps.append(("rename back", partial(docker.rename, swap.old_id, swap.name)))
        if swap.stopped and swap.was_running:
            steps.append(("start old", partial(docker.start, swap.old_id)))
        for label, step in steps:
            try:
                await step()
            except ActionFailed as exc:
                errors.append(f"{swap.name} {label}: {exc.message}")
    return errors
