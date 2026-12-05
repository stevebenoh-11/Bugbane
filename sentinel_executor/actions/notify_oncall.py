"""notify_oncall {message, severity}: stub. Logs one structured line; no external call."""

from __future__ import annotations

import json
import logging
from typing import Any, Literal

from pydantic import Field

from sentinel_executor.actions.base import ActionContext, ActionParams, ActionSpec, Change, Preview

log = logging.getLogger("sentinel_executor.notify")


class Params(ActionParams):
    message: str = Field(min_length=1, max_length=500)
    severity: Literal["info", "warning", "critical"] = "warning"


async def simulate(ctx: ActionContext, params: Params) -> Preview:
    return Preview(changes=[Change("oncall", "notification", None, params.message)])


async def run(ctx: ActionContext, params: Params) -> dict[str, Any]:
    sent_at = ctx.now().isoformat()
    log.warning(
        json.dumps(
            {
                "event": "notify_oncall",
                "severity": params.severity,
                "message": params.message,
                "at": sent_at,
            },
            ensure_ascii=True,
        )
    )
    return {"notified": "stub", "severity": params.severity, "message": params.message}


SPEC = ActionSpec(Params, simulate, run)
