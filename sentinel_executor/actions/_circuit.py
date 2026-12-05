"""Open or close the circuit breaker for a service on every ShopLite caller (D-022).

Each caller exposes `POST /admin/circuit/{target}` (header `X-Admin-Token`); a 404 means the
caller does not call that target and is skipped.
"""

from __future__ import annotations

from typing import Any, Final, Literal

import httpx

from sentinel_executor.actions.base import ActionContext, Change, Preview
from sentinel_executor.errors import ActionFailed

_TIMEOUT: Final = httpx.Timeout(5.0)
Command = Literal["open", "close"]


def _callers(ctx: ActionContext, service: str) -> list[tuple[str, str]]:
    return sorted((n, u) for n, u in ctx.settings.admin_urls.items() if n != service)


def _headers(ctx: ActionContext) -> dict[str, str]:
    return {"X-Admin-Token": ctx.settings.shop_admin_token}


def _state_after(command: Command) -> str:
    return "open" if command == "open" else "closed"


async def preview(ctx: ActionContext, service: str, command: Command) -> Preview:
    out = Preview()
    for caller, url in _callers(ctx, service):
        try:
            resp = await ctx.admin_http.get(
                f"{url}/admin/circuit", headers=_headers(ctx), timeout=_TIMEOUT
            )
        except httpx.HTTPError as exc:
            out.warnings.append(f"{caller}: admin API unreachable ({type(exc).__name__})")
            continue
        if resp.status_code != 200:
            out.warnings.append(f"{caller}: admin API returned HTTP {resp.status_code}")
            continue
        try:
            states = resp.json()
        except ValueError:
            out.warnings.append(f"{caller}: admin API returned invalid JSON")
            continue
        if isinstance(states, dict) and service in states:
            out.changes.append(
                Change(caller, f"circuit[{service}]", states[service], _state_after(command))
            )
    if not out.changes and not out.warnings:
        out.warnings.append(f"no caller has a circuit breaker for {service}")
    return out


async def apply(ctx: ActionContext, service: str, command: Command) -> dict[str, Any]:
    changed: list[str] = []
    skipped: list[str] = []
    errors: dict[str, str] = {}
    for caller, url in _callers(ctx, service):
        try:
            resp = await ctx.admin_http.post(
                f"{url}/admin/circuit/{service}",
                json={"state": command},
                headers=_headers(ctx),
                timeout=_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            errors[caller] = f"unreachable ({type(exc).__name__})"
            continue
        if resp.status_code == 200:
            changed.append(caller)
        elif resp.status_code == 404:
            skipped.append(caller)
        else:
            errors[caller] = f"HTTP {resp.status_code}"
    result: dict[str, Any] = {
        "service": service,
        "state": _state_after(command),
        "callers_changed": changed,
        "callers_skipped": skipped,
    }
    if errors:
        result["errors"] = errors
        failed = ", ".join(f"{c}: {e}" for c, e in sorted(errors.items()))
        raise ActionFailed(f"could not {command} the {service} circuit on {failed}", result)
    if not changed:
        raise ActionFailed(f"no caller has a circuit breaker for {service}", result)
    return result
