"""WebSocket /ws: metrics.tick on every telemetry.tick, clean unsubscribe on disconnect.

`with TestClient(app)` gives every session the same event loop (portal), so publishing through
`ws.portal.call(bus.publish, ...)` happens on the loop the subscriptions live on, as in production.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient

from sentinel_brain.bus import EventBus
from sentinel_brain.collectors.model import EdgeSample
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.tests.brain_api_support import (
    APP_SERVICES,
    T0,
    make_app,
    make_state,
    record,
)

BUS_TS = T0 + timedelta(minutes=5)


def _assert_tick(msg: dict[str, Any], ts: str) -> None:
    assert set(msg) == {"type", "ts", "data"}
    assert msg["type"] == "metrics.tick"
    assert msg["ts"] == ts
    assert set(msg["data"]) == {"services", "graph"}
    services = msg["data"]["services"]
    assert [s["name"] for s in services] == list(APP_SERVICES)
    assert set(services[0]) >= {"name", "status", "metrics", "slo", "updated_at"}
    assert set(msg["data"]["graph"]) == {"edges"}
    assert all(
        set(e) == {"source", "target", "declared", "discovered", "rps", "error_rate"}
        for e in msg["data"]["graph"]["edges"]
    )


def test_ws_sends_tick_on_connect_and_on_every_telemetry_tick() -> None:
    store = TelemetryStore()
    record(store, T0, edges=[EdgeSample("gateway", "orders", "http", 15.2, 0.0)])
    bus = EventBus(clock=lambda: BUS_TS)

    with (
        TestClient(make_app(make_state(store, bus=bus))) as client,
        client.websocket_connect("/ws?token=ignored-until-phase-5") as ws,
    ):
        first = ws.receive_json()
        _assert_tick(first, "2026-12-05T10:00:00Z")  # data timestamp of the latest sample
        edge = next(
            e
            for e in first["data"]["graph"]["edges"]
            if (e["source"], e["target"]) == ("gateway", "orders")
        )
        assert edge["discovered"] and edge["rps"] == 15.2
        assert bus.subscriber_count == 1

        ws.portal.call(bus.publish, "telemetry.tick", {})
        _assert_tick(ws.receive_json(), "2026-12-05T10:05:00Z")
        ws.portal.call(bus.publish, "docker.event", {"action": "die"})  # not forwarded
        ws.portal.call(bus.publish, "telemetry.tick", {})
        _assert_tick(ws.receive_json(), "2026-12-05T10:05:00Z")

    assert bus.subscriber_count == 0


def test_ws_without_data_waits_for_first_tick() -> None:
    bus = EventBus(clock=lambda: BUS_TS)
    with (
        TestClient(make_app(make_state(TelemetryStore(), bus=bus))) as client,
        client.websocket_connect("/ws") as ws,
    ):
        ws.portal.call(bus.publish, "telemetry.tick", {})
        msg = ws.receive_json()
        _assert_tick(msg, "2026-12-05T10:05:00Z")  # no connect-time tick came first
        assert {s["status"] for s in msg["data"]["services"]} == {"unknown"}
    assert bus.subscriber_count == 0


def test_ws_every_client_gets_ticks_and_unsubscribes() -> None:
    bus = EventBus(clock=lambda: BUS_TS)
    with TestClient(make_app(make_state(TelemetryStore(), bus=bus))) as client:
        with client.websocket_connect("/ws") as a, client.websocket_connect("/ws") as b:
            assert bus.subscriber_count == 2
            a.portal.call(bus.publish, "telemetry.tick", {})
            assert a.receive_json()["type"] == "metrics.tick"
            assert b.receive_json()["type"] == "metrics.tick"
        assert bus.subscriber_count == 0
