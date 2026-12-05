"""isolate_service {service}: open the service's circuit breaker on every caller."""

from __future__ import annotations

from typing import Any

from sentinel_executor.actions import _circuit
from sentinel_executor.actions.base import ActionContext, ActionSpec, Preview, ServiceParams


class Params(ServiceParams):
    pass


async def simulate(ctx: ActionContext, params: Params) -> Preview:
    return await _circuit.preview(ctx, params.service, "open")


async def run(ctx: ActionContext, params: Params) -> dict[str, Any]:
    return await _circuit.apply(ctx, params.service, "open")


SPEC = ActionSpec(Params, simulate, run)
