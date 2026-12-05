"""flush_cache {}: Redis FLUSHDB on the ShopLite cache (REDIS_URL's db)."""

from __future__ import annotations

from typing import Any

from sentinel_executor.actions.base import ActionContext, ActionParams, ActionSpec, Change, Preview
from sentinel_executor.errors import ActionFailed


class Params(ActionParams):
    pass


def _target(ctx: ActionContext) -> str:
    t = ctx.redis.target
    return f"redis://{t.host}:{t.port}/{t.db}"


async def simulate(ctx: ActionContext, params: Params) -> Preview:
    try:
        keys = await ctx.redis.run("DBSIZE")
    except ActionFailed as exc:
        return Preview(
            changes=[Change(_target(ctx), "keys", None, 0)],
            warnings=[f"could not read the key count: {exc.message}"],
        )
    return Preview(changes=[Change(_target(ctx), "keys", keys, 0)])


async def run(ctx: ActionContext, params: Params) -> dict[str, Any]:
    keys = await ctx.redis.run("DBSIZE")
    reply = await ctx.redis.run("FLUSHDB")
    if reply != "OK":
        raise ActionFailed(f"FLUSHDB answered {reply!r}")
    return {"target": _target(ctx), "keys_flushed": keys}


SPEC = ActionSpec(Params, simulate, run)
