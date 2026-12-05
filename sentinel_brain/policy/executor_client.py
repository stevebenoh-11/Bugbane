"""HTTP client for sentinel-executor (docs/API.md "Executor"): signed tickets only.

The brain never touches Docker for writes; every change goes through `POST /execute` with a ticket
signed with EXECUTOR_SHARED_SECRET. Errors come back as ExecutorError with the executor's code,
or `unavailable` when it cannot be reached.
"""

from __future__ import annotations

import logging
from typing import Any, Final

import httpx

from sentinel_brain.policy.model import (
    Change,
    ExecResult,
    ExecutorError,
    Simulation,
    Ticket,
)
from sentinel_brain.policy.tickets import sign

log = logging.getLogger(__name__)

# A rollback recreates every replica and waits up to 60 s each for health (4 replicas max).
EXECUTE_TIMEOUT_S: Final = 300.0
SIMULATE_TIMEOUT_S: Final = 15.0
HEALTH_TIMEOUT_S: Final = 3.0


def _error_of(response: httpx.Response) -> ExecutorError:
    try:
        body = response.json()
        err = body.get("error", {}) if isinstance(body, dict) else {}
        code = str(err.get("code") or f"http_{response.status_code}")
        message = str(err.get("message") or response.reason_phrase)
    except ValueError:
        code, message = f"http_{response.status_code}", response.reason_phrase
    return ExecutorError(code, message, response.status_code)


class HttpExecutorClient:
    def __init__(
        self,
        base_url: str,
        secret: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._secret = secret
        self._client = httpx.AsyncClient(base_url=base_url.rstrip("/"), transport=transport)

    def __repr__(self) -> str:  # never show the secret
        return f"HttpExecutorClient({self._client.base_url})"

    async def _post(self, path: str, ticket: Ticket, timeout_s: float) -> dict[str, Any]:
        body = {"ticket": ticket.as_json(), "signature": sign(ticket, self._secret)}
        try:
            response = await self._client.post(path, json=body, timeout=timeout_s)
        except httpx.HTTPError as exc:
            raise ExecutorError(
                "unavailable", f"executor unreachable: {type(exc).__name__}"
            ) from exc
        if response.status_code != 200:
            raise _error_of(response)
        data = response.json()
        if not isinstance(data, dict):
            raise ExecutorError("bad_response", "executor returned a non-object body", 200)
        return data

    async def execute(self, ticket: Ticket) -> ExecResult:
        data = await self._post("/execute", ticket, EXECUTE_TIMEOUT_S)
        status = data.get("status")
        if status not in ("succeeded", "failed", "duplicate"):
            raise ExecutorError("bad_response", f"unknown execution status {status!r}", 200)
        result = data.get("result")
        error = data.get("error")
        # A duplicate carries the first run's outcome (D-007): a failed or interrupted first run
        # must not read as success.
        original = data.get("original_status")
        if status == "duplicate" and original in ("failed", "in_progress") and not error:
            error = f"duplicate of a {original} execution"
        return ExecResult(
            ticket_id=str(data.get("ticket_id", ticket.ticket_id)),
            idempotency_key=str(data.get("idempotency_key", ticket.idempotency_key)),
            status=status,
            result=result if isinstance(result, dict) else {},
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
            error=str(error) if error else None,
        )

    async def simulate(self, ticket: Ticket) -> Simulation:
        data = await self._post("/simulate", ticket, SIMULATE_TIMEOUT_S)
        changes = tuple(
            Change(
                target=str(c.get("target", "")),
                field=str(c.get("field", "")),
                before=c.get("before"),
                after=c.get("after"),
            )
            for c in data.get("changes") or []
            if isinstance(c, dict)
        )
        warnings = tuple(str(w) for w in data.get("warnings") or [])
        return Simulation(str(data.get("action_id", ticket.action_id)), changes, warnings)

    async def health(self) -> str:
        try:
            response = await self._client.get("/health", timeout=HEALTH_TIMEOUT_S)
        except httpx.HTTPError:
            return "down"
        return "ok" if response.status_code == 200 else "down"

    async def aclose(self) -> None:
        await self._client.aclose()
