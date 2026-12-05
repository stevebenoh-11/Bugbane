"""deploy {service, version}: operator-only deploy (POST /api/deploy), same recreate as rollback."""

from __future__ import annotations

from typing import Any

from sentinel_executor.actions import _recreate
from sentinel_executor.actions.base import (
    ActionContext,
    ActionSpec,
    Preview,
    ServiceParams,
    Version,
)


class Params(ServiceParams):
    version: Version


async def simulate(ctx: ActionContext, params: Params) -> Preview:
    return await _recreate.preview(ctx, params.service, params.version)


async def run(ctx: ActionContext, params: Params) -> dict[str, Any]:
    return await _recreate.recreate(ctx, params.service, params.version)


SPEC = ActionSpec(Params, simulate, run)
