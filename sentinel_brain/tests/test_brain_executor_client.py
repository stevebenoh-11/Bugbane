"""HttpExecutorClient: signed requests, result parsing, error mapping (no network)."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from sentinel_brain.policy.executor_client import HttpExecutorClient
from sentinel_brain.policy.model import ExecutorError, Ticket
from sentinel_brain.policy.tickets import sign, verify

SECRET = "unit-secret"  # noqa: S105 - test-only HMAC key
TICKET = Ticket(
    ticket_id="TKT-0000beef",
    action_id="restart_service",
    params={"service": "orders"},
    incident_id="INC-0004",
    idempotency_key="INC-0004:PLAN-0005:0",
    origin="planner",
    issued_at="2026-12-05T10:16:30Z",
    expires_at="2026-12-05T10:21:30Z",
)


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> HttpExecutorClient:
    return HttpExecutorClient(
        "http://executor:8100", SECRET, transport=httpx.MockTransport(handler)
    )


async def test_execute_sends_a_verifiable_signature_and_parses_the_result() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/execute"
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(
            200,
            json={
                "ticket_id": body["ticket"]["ticket_id"],
                "idempotency_key": body["ticket"]["idempotency_key"],
                "status": "succeeded",
                "result": {"containers": ["sentinel-orders-1"]},
                "started_at": "2026-12-05T10:16:31Z",
                "finished_at": "2026-12-05T10:16:35Z",
            },
        )

    client = _client(handler)
    result = await client.execute(TICKET)
    await client.aclose()
    assert result.status == "succeeded"
    assert result.result == {"containers": ["sentinel-orders-1"]}
    body = seen[0]
    assert body["ticket"] == TICKET.as_json()
    assert body["signature"] == sign(TICKET, SECRET)
    assert verify(TICKET, str(body["signature"]), SECRET)
    assert SECRET not in repr(client)


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "bad_signature"),
        (410, "ticket_expired"),
        (403, "unmanaged_target"),
        (422, "validation_error"),
    ],
)
async def test_executor_errors_keep_their_code(status: int, code: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status, json={"error": {"code": code, "message": "no", "details": {}}}
        )

    client = _client(handler)
    with pytest.raises(ExecutorError) as err:
        await client.execute(TICKET)
    assert (err.value.code, err.value.status_code) == (code, status)


async def test_unreachable_executor_is_unavailable_and_health_down() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = _client(handler)
    with pytest.raises(ExecutorError) as err:
        await client.execute(TICKET)
    assert err.value.code == "unavailable"
    assert await client.health() == "down"


async def test_simulate_and_health() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "version": "0.1.0"})
        return httpx.Response(
            200,
            json={
                "action_id": "restart_service",
                "changes": [
                    {
                        "target": "sentinel-orders-1",
                        "field": "state",
                        "before": "running",
                        "after": "restarted",
                    }
                ],
                "warnings": [],
            },
        )

    client = _client(handler)
    sim = await client.simulate(TICKET)
    assert sim.changes[0].target == "sentinel-orders-1"
    assert sim.as_json()["changes"][0]["after"] == "restarted"
    assert await client.health() == "ok"


async def test_unknown_status_is_a_bad_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "maybe"})

    with pytest.raises(ExecutorError) as err:
        await _client(handler).execute(TICKET)
    assert err.value.code == "bad_response"
