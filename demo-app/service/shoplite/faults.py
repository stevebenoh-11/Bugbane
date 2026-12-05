"""Request-path faults: injected latency/errors and the v2 bug.

Attached as a dependency to the role routers only, so /health, /metrics, /chaos and /admin are never
affected, and the route template is known when a fault fires.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Final

from fastapi import Request

from shoplite.context import AppContext
from shoplite.store import StoreUnavailable

BUG_FAILURE_PCT: Final = 30.0
BUG_SLOW_QUERY_S: Final = 0.3
V2_BUG_LOG_LINE: Final = "unhandled exception in request handler: KeyError: 'currency'"
CHAOS_ERROR_LOG_LINE: Final = "internal error while processing request"


class InjectedFailure(Exception):
    """Turns into an HTTP error response; `log_line` is what a real failure would have logged."""

    def __init__(self, status: int, log_line: str) -> None:
        super().__init__(log_line)
        self.status = status
        self.log_line = log_line


def route_of(request: Request) -> str:
    return str(getattr(request.scope.get("route"), "path", "unmatched"))


def build_fault_dependency(ctx: AppContext) -> Callable[[Request], Awaitable[None]]:
    async def apply_faults(request: Request) -> None:
        delay_s = ctx.chaos.injected_delay_s()
        if delay_s > 0:
            await asyncio.sleep(delay_s)
        if ctx.chaos.should_fail():
            raise InjectedFailure(500, CHAOS_ERROR_LOG_LINE)
        if ctx.settings.bug_mode == "slow_query_and_500s":
            await _v2_bug(ctx)

    return apply_faults


async def _v2_bug(ctx: AppContext) -> None:
    try:
        if ctx.store is not None:
            await ctx.store.slow_query(BUG_SLOW_QUERY_S)
        else:
            await asyncio.sleep(BUG_SLOW_QUERY_S)
    except StoreUnavailable as exc:
        raise InjectedFailure(503, f"database unavailable: {exc}") from exc
    if ctx.rng.random() * 100 < BUG_FAILURE_PCT:
        raise InjectedFailure(500, V2_BUG_LOG_LINE)
