"""rollback_deployment {service, target_version}: recreate the service on `shoplite:<version>`.

Whether the version is known-good is the brain's policy decision (BUILD_PLAN 8.6); the executor
only requires the image to exist locally.
"""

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
    target_version: Version


async def simulate(ctx: ActionContext, params: Params) -> Preview:
    return await _recreate.preview(ctx, params.service, params.target_version)


async def run(ctx: ActionContext, params: Params) -> dict[str, Any]:
    return await _recreate.recreate(ctx, params.service, params.target_version)


SPEC = ActionSpec(Params, simulate, run)
