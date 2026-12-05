"""Circuit-breaker, cache and notification actions (ShopLite admin API, Redis RESP)."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

import httpx
import pytest

from sentinel_executor.adapters.redis_client import RedisClient, encode_command, parse_redis_url
from sentinel_executor.settings import ExecutorSettings
from sentinel_executor.tests.conftest import AppFactory
from sentinel_executor.tests.fakes import FakeRedis, FakeShopAdmin
from sentinel_executor.tests.helpers import ADMIN_TOKEN, TicketFactory, signed

pytestmark = pytest.mark.unit


async def execute(
    client: httpx.AsyncClient, tickets: TicketFactory, action: str, params: dict[str, Any]
) -> httpx.Response:
    return await client.post("/execute", json=signed(tickets(action, params)))


# ---------- isolate / unisolate ----------
async def test_isolate_opens_the_breaker_on_every_caller_with_the_token(
    client: httpx.AsyncClient, tickets: TicketFactory, admin: FakeShopAdmin
) -> None:
    resp = await execute(client, tickets, "isolate_service", {"service": "inventory"})

    body = resp.json()
    assert body["status"] == "succeeded", body
    assert body["result"] == {
        "service": "inventory",
        "state": "open",
        "callers_changed": ["gateway", "orders"],
        "callers_skipped": ["payments"],
    }
    posts = admin.posts()
    assert {(host, path) for host, path, _, _ in posts} == {
        ("gateway", "/admin/circuit/inventory"),
        ("orders", "/admin/circuit/inventory"),
        ("payments", "/admin/circuit/inventory"),
    }
    assert all(b == {"state": "open"} and t == ADMIN_TOKEN for _, _, b, t in posts)
    assert "inventory" not in {host for host, _, _, _ in posts}  # never the target itself
    assert admin.breakers["gateway"]["inventory"] == "open"
    assert admin.breakers["orders"]["inventory"] == "open"


async def test_unisolate_closes_the_breakers(
    client: httpx.AsyncClient, tickets: TicketFactory, admin: FakeShopAdmin
) -> None:
    await execute(client, tickets, "isolate_service", {"service": "payments"})

    resp = await execute(client, tickets, "unisolate_service", {"service": "payments"})

    assert resp.json()["result"]["callers_changed"] == ["orders"]
    assert resp.json()["result"]["state"] == "closed"
    assert admin.breakers["orders"]["payments"] == "closed"
    assert admin.posts()[-1][2] == {"state": "close"}


async def test_isolate_fails_when_no_caller_has_the_breaker(
    client: httpx.AsyncClient, tickets: TicketFactory
) -> None:
    resp = await execute(client, tickets, "isolate_service", {"service": "gateway"})

    body = resp.json()
    assert body["status"] == "failed"
    assert body["error"] == "no caller has a circuit breaker for gateway"
    assert body["result"]["callers_changed"] == []


async def test_isolate_reports_unreachable_callers_as_failure(
    client: httpx.AsyncClient, tickets: TicketFactory, admin: FakeShopAdmin
) -> None:
    admin.down.add("orders")

    resp = await execute(client, tickets, "isolate_service", {"service": "inventory"})

    body = resp.json()
    assert body["status"] == "failed"
    assert "orders: unreachable" in body["error"]
    assert body["result"]["callers_changed"] == ["gateway"]


async def test_isolate_with_a_wrong_token_fails(
    make_client: AppFactory,
    settings: ExecutorSettings,
    tickets: TicketFactory,
    admin: FakeShopAdmin,
) -> None:
    client = await make_client(replace(settings, shop_admin_token="wrong"))  # noqa: S106

    resp = await execute(client, tickets, "isolate_service", {"service": "inventory"})

    assert resp.json()["status"] == "failed"
    assert "HTTP 401" in resp.json()["error"]
    assert admin.breakers["gateway"]["inventory"] == "closed"


async def test_isolate_simulation_reads_current_breaker_state(
    client: httpx.AsyncClient, tickets: TicketFactory, admin: FakeShopAdmin
) -> None:
    ticket = tickets("isolate_service", {"service": "inventory"})

    resp = await client.post("/simulate", json=signed(ticket))

    assert resp.json()["changes"] == [
        {"target": "gateway", "field": "circuit[inventory]", "before": "closed", "after": "open"},
        {"target": "orders", "field": "circuit[inventory]", "before": "closed", "after": "open"},
    ]
    assert admin.posts() == []


# ---------- flush_cache ----------
async def test_flush_cache_sends_flushdb(
    client: httpx.AsyncClient, tickets: TicketFactory, redis: FakeRedis
) -> None:
    resp = await execute(client, tickets, "flush_cache", {})

    body = resp.json()
    assert body["status"] == "succeeded", body
    assert body["result"]["keys_flushed"] == 7
    assert ["FLUSHDB"] in redis.commands
    assert redis.keys == 0


async def test_flush_cache_selects_a_non_zero_db_and_authenticates(redis: FakeRedis) -> None:
    client = RedisClient(f"redis://:pw@127.0.0.1:{redis.port}/3")

    reply = await client.run("FLUSHDB")

    assert reply == "OK"
    assert redis.commands == [["AUTH", "pw"], ["SELECT", "3"], ["FLUSHDB"]]


async def test_flush_cache_fails_cleanly_when_redis_is_down(
    make_client: AppFactory, settings: ExecutorSettings, tickets: TicketFactory
) -> None:
    client = await make_client(replace(settings, redis_url="redis://127.0.0.1:1/0"))

    resp = await execute(client, tickets, "flush_cache", {})

    assert resp.json()["status"] == "failed"
    assert resp.json()["error"].startswith("redis DBSIZE failed")


def test_redis_url_parsing_and_resp_encoding() -> None:
    target = parse_redis_url("redis://redis:6379/2")

    assert (target.host, target.port, target.db, target.password) == ("redis", 6379, 2, None)
    assert parse_redis_url("redis://cache").port == 6379
    assert encode_command("SELECT", "2") == b"*2\r\n$6\r\nSELECT\r\n$1\r\n2\r\n"
    with pytest.raises(ValueError):
        parse_redis_url("http://redis:6379/0")


# ---------- notify_oncall ----------
async def test_notify_oncall_is_a_logged_stub(
    client: httpx.AsyncClient, tickets: TicketFactory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    resp = await execute(
        client, tickets, "notify_oncall", {"message": "orders is down", "severity": "critical"}
    )

    body = resp.json()
    assert body["status"] == "succeeded"
    assert body["result"] == {
        "notified": "stub",
        "severity": "critical",
        "message": "orders is down",
    }
    assert any('"event": "notify_oncall"' in r.getMessage() for r in caplog.records)


async def test_request_log_never_contains_the_secret_or_signature(
    client: httpx.AsyncClient, tickets: TicketFactory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    request = signed(tickets("notify_oncall", {"message": "hello"}))

    await client.post("/execute", json=request)
    await client.post("/execute", json={**request, "signature": "00" * 32})

    text = "\n".join(r.getMessage() for r in caplog.records)
    assert '"status": "succeeded"' in text
    assert '"status": "rejected:bad_signature"' in text
    assert request["signature"] not in text
    assert "test-secret" not in text
