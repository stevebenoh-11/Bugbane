"""deploy {service, version}: operator-only deploy (POST /api/deploy), same recreate as rollback."""

from __future__ import annotations

from typing import Any

from sentinel_executor.actions import _recreate
from sentinel_executor.actions.base import (
    ActionContext,
    ActionSpec,
    Preview,
    ServiceParams,
    Timestamp,
    Version,
)


class Params(ServiceParams):
    version: Version
    # Backdated deploy time (Chaos Lab S8, D-052); default: now.
    deployed_at: Timestamp | None = None


async def simulate(ctx: ActionContext, params: Params) -> Preview:
    return await _recreate.preview(ctx, params.service, params.version)


async def run(ctx: ActionContext, params: Params) -> dict[str, Any]:
    return await _recreate.recreate(
        ctx, params.service, params.version, deployed_at=params.deployed_at
    )


SPEC = ActionSpec(Params, simulate, run)
