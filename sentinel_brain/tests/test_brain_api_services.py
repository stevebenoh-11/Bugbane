"""GET /api/services and GET /api/services/{name}/metrics (docs/API.md)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sentinel_brain.api.state import baseline_progress
from sentinel_brain.collectors.model import SIGNALS
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.tests.brain_api_support import (
    APP_SERVICES,
    T0,
    container,
    fill,
    make_app,
    make_state,
    prom_sample,
    record,
)

ITEM_KEYS = {
    "name",
    "criticality",
    "owner",
    "version",
    "replicas",
    "status",
    "slo",
    "metrics",
    "open_incident_id",
    "updated_at",
}
METRIC_KEYS = {
    "rps",
    "p95_ms",
    "error_rate",
    "cpu_pct",
    "mem_pct",
    "mem_mb",
    "restarts",
    "db_pool_in_use",
    "health",
}


def _client(store: TelemetryStore, *, warmup_s: float = 180.0) -> TestClient:
    return TestClient(make_app(make_state(store, warmup_s=warmup_s)))


def _error(resp: Any, status: int, code: str) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    body: dict[str, Any] = resp.json()
    assert set(body) == {"error"}
    err: dict[str, Any] = body["error"]
    assert set(err) == {"code", "message", "details"}
    assert err["code"] == code
    assert isinstance(err["message"], str) and err["message"]
    return err


# ---------- GET /api/services ----------
def test_services_shape_and_values() -> None:
    store = TelemetryStore()
    record(
        store,
        T0,
        prom={name: prom_sample(name) for name in APP_SERVICES}
        | {"payments": prom_sample("payments", error_rate=0.05)},
        containers=[
            container("gateway"),
            container("orders", restarts=3),
            container("payments"),
            container("shop-db"),
            container("redis"),
        ],
    )
    resp = _client(store).get("/api/services")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"items", "total", "baseline"}
    assert body["total"] == 4
    assert [i["name"] for i in body["items"]] == list(APP_SERVICES)
    for item in body["items"]:
        assert set(item) == ITEM_KEYS
        assert set(item["metrics"]) == METRIC_KEYS
        assert set(item["slo"]) == {"latency_p95_ms", "error_rate"}
        assert item["open_incident_id"] is None
        assert item["updated_at"] == "2026-12-05T10:00:00Z"

    items = {i["name"]: i for i in body["items"]}
    orders = items["orders"]
    assert orders["criticality"] == "high" and orders["owner"] == "team-orders"
    assert orders["version"] == "v1" and orders["replicas"] == 1
    assert orders["status"] == "healthy"
    assert orders["slo"] == {"latency_p95_ms": 400, "error_rate": 0.02}
    assert orders["metrics"] == {
        "rps": 12.44,
        "p95_ms": 84.0,
        "error_rate": 0.0021,
        "cpu_pct": 7.5,
        "mem_pct": 31.3,
        "mem_mb": 80.1,
        "restarts": 3,
        "db_pool_in_use": 2,
        "health": "healthy",
    }
    assert isinstance(orders["metrics"]["restarts"], int)
    assert isinstance(orders["metrics"]["db_pool_in_use"], int)
    assert items["payments"]["status"] == "degraded"  # 5 % errors > 1 % SLO
    inventory = items["inventory"]  # no container -> down
    assert inventory["status"] == "down" and inventory["replicas"] == 0
    assert inventory["metrics"]["health"] == "down" and inventory["metrics"]["cpu_pct"] is None


def test_services_before_any_data() -> None:
    body = _client(TelemetryStore()).get("/api/services").json()
    assert body["total"] == 4
    assert body["baseline"] == {"state": "learning", "progress": 0.0}
    for item in body["items"]:
        assert item["status"] == "unknown"
        assert item["updated_at"] is None and item["version"] is None
        assert item["metrics"]["health"] == "unknown"
        assert all(item["metrics"][k] is None for k in METRIC_KEYS - {"health"})


@pytest.mark.parametrize(
    ("samples", "expected"),
    [
        (1, {"state": "learning", "progress": 0.0}),
        (19, {"state": "learning", "progress": 0.5}),  # 90 s covered of 180 s
        (37, {"state": "ready", "progress": 1.0}),  # exactly 180 s
        (60, {"state": "ready", "progress": 1.0}),  # capped
    ],
)
def test_services_baseline_progress(samples: int, expected: dict[str, Any]) -> None:
    store = TelemetryStore()
    fill(store, samples)
    assert _client(store).get("/api/services").json()["baseline"] == expected


def test_baseline_progress_function() -> None:
    store = TelemetryStore()
    state = make_state(store, warmup_s=100.0)
    assert baseline_progress(state) == ("learning", 0.0)
    fill(store, 6)  # 25 s
    assert baseline_progress(state) == ("learning", 0.25)
    fill(store, 3, start=T0 + timedelta(seconds=100))
    assert baseline_progress(state) == ("ready", 1.0)


# ---------- GET /api/services/{name}/metrics ----------
def test_metrics_default_window_all_signals() -> None:
    store = TelemetryStore()
    last = fill(store, 20)
    body = _client(store).get("/api/services/orders/metrics").json()
    assert set(body) == {"service", "window_s", "step_s", "series", "baseline"}
    assert body["service"] == "orders"
    assert body["window_s"] == 900 and body["step_s"] == 5
    assert list(body["series"]) == list(SIGNALS)
    assert list(body["baseline"]) == list(SIGNALS)
    p95 = body["series"]["p95_ms"]
    assert len(p95) == 20
    assert p95[0] == ["2026-12-05T10:00:00Z", 84.0]
    assert p95[-1][0] == last.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert body["baseline"]["p95_ms"] == {"mean": 84.04, "std": 0.0}


def test_metrics_window_signals_and_baseline() -> None:
    store = TelemetryStore()
    for i in range(30):
        record(
            store,
            T0 + timedelta(seconds=5 * i),
            prom={n: prom_sample(n, p95_ms=80.0 if i % 2 else 90.0) for n in APP_SERVICES},
        )
    client = _client(store)
    body = client.get("/api/services/orders/metrics?window=1m&signals=p95_ms,error_rate").json()
    assert body["window_s"] == 60
    assert list(body["series"]) == ["p95_ms", "error_rate"]
    assert len(body["series"]["p95_ms"]) == 12  # (last-60 s, last]
    assert body["baseline"]["p95_ms"] == {"mean": 85.0, "std": 5.0}
    assert body["baseline"]["error_rate"]["mean"] == pytest.approx(0.00213)

    body = client.get("/api/services/orders/metrics?window=90s&signals=rps").json()
    assert body["window_s"] == 90 and list(body["series"]) == ["rps"]
    assert len(body["series"]["rps"]) == 18
    assert client.get("/api/services/orders/metrics?window=30m").json()["window_s"] == 1800


def test_metrics_service_without_data_has_empty_series() -> None:
    body = _client(TelemetryStore()).get("/api/services/payments/metrics?signals=rps").json()
    assert body["series"] == {"rps": []}
    assert body["baseline"] == {"rps": None}


@pytest.mark.parametrize("window", ["30s", "59s", "31m", "1801s", "0m", "15h", "abc", "", "-5m"])
def test_metrics_bad_window_is_400(window: str) -> None:
    resp = _client(TelemetryStore()).get(f"/api/services/orders/metrics?window={window}")
    _error(resp, 400, "bad_request")


def test_metrics_unknown_signal_is_400() -> None:
    resp = _client(TelemetryStore()).get("/api/services/orders/metrics?signals=p95_ms,latency")
    err = _error(resp, 400, "bad_request")
    assert err["details"]["unknown"] == ["latency"]


@pytest.mark.parametrize("name", ["nope", "shop-db"])
def test_metrics_unknown_service_is_404(name: str) -> None:
    resp = _client(TelemetryStore()).get(f"/api/services/{name}/metrics")
    _error(resp, 404, "not_found")
