"""/execute and /simulate: signature, expiry, validation, idempotency ledger (D-007)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import httpx
import pytest

from sentinel_executor.ledger import Ledger
from sentinel_executor.settings import ExecutorSettings
from sentinel_executor.tests.conftest import AppFactory
from sentinel_executor.tests.fakes import FakeDocker, FakeRedis, FakeShopAdmin
from sentinel_executor.tests.helpers import Clock, TicketFactory, signed

pytestmark = pytest.mark.unit
ORDERS = {"service": "orders"}


def assert_error(resp: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    body = resp.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message", "details"}
    assert body["error"]["code"] == code
    return dict(body["error"])


async def test_valid_ticket_executes_and_reports_success(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    ticket = tickets("restart_service", ORDERS)

    resp = await client.post("/execute", json=signed(ticket))

    assert resp.status_code == 200
    body = resp.json()
    assert body["ticket_id"] == ticket["ticket_id"]
    assert body["idempotency_key"] == ticket["idempotency_key"]
    assert body["status"] == "succeeded"
    assert body["result"] == {"containers": ["sentinel-orders-1"]}
    assert body["started_at"] == "2026-12-05T10:17:00Z"
    assert body["finished_at"] == "2026-12-05T10:17:00Z"
    assert "error" not in body
    assert docker.count("POST", "/restart") == 1


async def test_bad_signature_is_401_and_runs_nothing(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    ticket = tickets("restart_service", ORDERS)
    request = signed(ticket, secret="wrong-secret")  # noqa: S106

    resp = await client.post("/execute", json=request)
    tampered = signed(ticket)
    tampered["ticket"] = {**ticket, "params": {"service": "payments"}}
    resp2 = await client.post("/execute", json=tampered)

    assert_error(resp, 401, "bad_signature")
    assert_error(resp2, 401, "bad_signature")
    assert docker.mutations() == []


async def test_expired_ticket_is_410(
    client: httpx.AsyncClient, tickets: TicketFactory, clock: Clock, docker: FakeDocker
) -> None:
    ticket = tickets("restart_service", ORDERS)
    clock.now = clock.now + timedelta(minutes=10)

    resp = await client.post("/execute", json=signed(ticket))

    assert_error(resp, 410, "ticket_expired")
    assert docker.mutations() == []


async def test_ticket_issued_in_the_future_is_rejected(
    client: httpx.AsyncClient, tickets: TicketFactory, clock: Clock
) -> None:
    ticket = tickets("restart_service", ORDERS)
    clock.now = clock.now - timedelta(minutes=2)

    resp = await client.post("/simulate", json=signed(ticket))

    assert_error(resp, 410, "ticket_expired")


async def test_unknown_action_is_422(client: httpx.AsyncClient, tickets: TicketFactory) -> None:
    resp = await client.post("/execute", json=signed(tickets("exec_shell", {"cmd": "rm -rf /"})))

    err = assert_error(resp, 422, "validation_error")
    assert err["details"]["errors"][0]["loc"] == ["ticket", "action_id"]


@pytest.mark.parametrize(
    ("action_id", "params", "loc"),
    [
        ("restart_service", {"service": "Orders; rm"}, ["ticket", "params", "service"]),
        ("restart_service", {"service": "orders", "force": True}, ["ticket", "params", "force"]),
        ("restart_service", {}, ["ticket", "params", "service"]),
        ("rollback_deployment", {"service": "orders", "target_version": "v1 && x"}, None),
        ("notify_oncall", {"message": ""}, ["ticket", "params", "message"]),
        ("notify_oncall", {"message": "x", "severity": "panic"}, ["ticket", "params", "severity"]),
        ("flush_cache", {"db": 3}, ["ticket", "params", "db"]),
    ],
)
async def test_bad_params_are_422_with_field_errors(
    client: httpx.AsyncClient,
    tickets: TicketFactory,
    docker: FakeDocker,
    action_id: str,
    params: dict[str, Any],
    loc: list[str] | None,
) -> None:
    resp = await client.post("/execute", json=signed(tickets(action_id, params)))

    err = assert_error(resp, 422, "validation_error")
    if loc is not None:
        assert loc in [e["loc"] for e in err["details"]["errors"]]
    assert docker.mutations() == []


async def test_malformed_ticket_and_body_are_422(
    client: httpx.AsyncClient, tickets: TicketFactory
) -> None:
    ticket = tickets("restart_service", ORDERS, origin="llm", extra_field=1)

    resp = await client.post("/execute", json=signed(ticket))
    resp2 = await client.post("/execute", json={"ticket": ticket})

    err = assert_error(resp, 422, "validation_error")
    locs = [e["loc"] for e in err["details"]["errors"]]
    assert ["ticket", "origin"] in locs
    assert ["ticket", "extra_field"] in locs
    assert_error(resp2, 422, "validation_error")


async def test_replayed_key_returns_duplicate_and_runs_once(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    ticket = tickets("restart_service", ORDERS)
    first = await client.post("/execute", json=signed(ticket))
    # A re-signed ticket with a new id but the same idempotency key (brain restarted).
    again = tickets("restart_service", ORDERS, idempotency_key=ticket["idempotency_key"])

    second = await client.post("/execute", json=signed(again))
    third = await client.post("/execute", json=signed(ticket))

    assert first.json()["status"] == "succeeded"
    for resp in (second, third):
        body = resp.json()
        assert resp.status_code == 200
        assert body["status"] == "duplicate"
        assert body["original_status"] == "succeeded"
        assert body["ticket_id"] == ticket["ticket_id"]
        assert body["result"] == first.json()["result"]
        assert body["started_at"] == first.json()["started_at"]
    assert docker.count("POST", "/restart") == 1


async def test_concurrent_duplicates_run_once(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    ticket = tickets("restart_service", ORDERS)

    responses = await asyncio.gather(
        *(client.post("/execute", json=signed(ticket)) for _ in range(5))
    )

    statuses = sorted(r.json()["status"] for r in responses)
    assert statuses == ["duplicate"] * 4 + ["succeeded"]
    assert all(
        r.json()["original_status"] == "succeeded"
        for r in responses
        if r.json()["status"] == "duplicate"
    )
    assert docker.count("POST", "/restart") == 1


async def test_ledger_survives_a_new_app_instance(
    make_client: AppFactory, tickets: TicketFactory, docker: FakeDocker
) -> None:
    ticket = tickets("restart_service", ORDERS)
    first_app = await make_client()
    await first_app.post("/execute", json=signed(ticket))

    second_app = await make_client()  # same state dir: the executor restarted
    resp = await second_app.post("/execute", json=signed(ticket))

    assert resp.json()["status"] == "duplicate"
    assert docker.count("POST", "/restart") == 1


async def test_key_left_in_progress_by_a_crash_is_never_rerun(
    client: httpx.AsyncClient,
    tickets: TicketFactory,
    docker: FakeDocker,
    settings: ExecutorSettings,
) -> None:
    ticket = tickets("restart_service", ORDERS)
    ledger = Ledger.in_dir(settings.state_dir)
    await ledger.begin(ticket["idempotency_key"], ticket["ticket_id"], "restart_service", "t0")

    resp = await client.post("/execute", json=signed(ticket))

    body = resp.json()
    assert body["status"] == "duplicate"
    assert body["original_status"] == "in_progress"
    assert body["finished_at"] is None
    assert body["result"] == {}
    assert docker.mutations() == []


async def test_execution_failure_is_200_failed_and_recorded(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    ticket = tickets("rollback_deployment", {"service": "orders", "target_version": "v0"})

    resp = await client.post("/execute", json=signed(ticket))
    replay = await client.post("/execute", json=signed(ticket))

    body = resp.json()
    assert resp.status_code == 200
    assert body["status"] == "failed"
    assert "shoplite:v0" in body["error"]
    assert replay.json()["status"] == "duplicate"
    assert replay.json()["original_status"] == "failed"
    assert replay.json()["error"] == body["error"]
    assert docker.mutations() == []


async def test_unexpected_exception_becomes_a_safe_failed_status(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    async def boom(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("secret internals")

    docker.transport.handler = boom

    resp = await client.post("/execute", json=signed(tickets("restart_service", ORDERS)))

    body = resp.json()
    assert body["status"] == "failed"
    assert body["error"] == "internal error (RuntimeError)"


async def test_unmanaged_service_is_403_and_not_recorded(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    ticket = tickets("restart_service", {"service": "redis"})

    resp = await client.post("/execute", json=signed(ticket))
    replay = await client.post("/execute", json=signed(ticket))
    sim = await client.post("/simulate", json=signed(ticket))

    assert_error(resp, 403, "unmanaged_target")
    assert_error(replay, 403, "unmanaged_target")
    assert_error(sim, 403, "unmanaged_target")
    assert docker.mutations() == []


async def test_simulate_changes_nothing_and_is_not_recorded(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    ticket = tickets("restart_service", ORDERS)

    sim = await client.post("/simulate", json=signed(ticket))
    executed = await client.post("/execute", json=signed(ticket))

    assert sim.status_code == 200
    assert sim.json() == {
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
    }
    # Same key executes afterwards: the simulation was not recorded in the ledger.
    assert executed.json()["status"] == "succeeded"
    assert docker.count("POST", "/restart") == 1


async def test_simulate_of_every_action_mutates_nothing(
    client: httpx.AsyncClient,
    tickets: TicketFactory,
    docker: FakeDocker,
    admin: FakeShopAdmin,
    redis: FakeRedis,
) -> None:
    docker.add("sentinel-orders-2", "orders")
    cases: list[tuple[str, dict[str, Any]]] = [
        ("restart_service", ORDERS),
        ("scale_out", ORDERS),
        ("scale_in", ORDERS),
        ("increase_memory_limit", ORDERS),
        ("rollback_deployment", {"service": "orders", "target_version": "v2"}),
        ("deploy", {"service": "orders", "version": "v2"}),
        ("isolate_service", {"service": "inventory"}),
        ("unisolate_service", {"service": "inventory"}),
        ("flush_cache", {}),
        ("notify_oncall", {"message": "hi"}),
    ]

    for action_id, params in cases:
        resp = await client.post("/simulate", json=signed(tickets(action_id, params)))
        assert resp.status_code == 200, (action_id, resp.text)
        assert resp.json()["changes"], action_id

    assert docker.mutations() == []
    assert admin.posts() == []
    assert [c[0] for c in redis.commands] == ["DBSIZE"]
