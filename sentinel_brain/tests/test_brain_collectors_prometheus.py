"""PrometheusCollector against a mocked /api/v1/query."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from sentinel_brain.collectors.prometheus import (
    QUERY_TEMPLATES,
    CollectorError,
    PrometheusCollector,
    render_queries,
)

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
BASE = "http://prom:9090"


def _vector(*items: tuple[dict[str, str], str]) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": m, "value": [1796468473.337, v]} for m, v in items],
        },
    }


RESPONSES: dict[str, dict[str, Any]] = {
    "rps": _vector(
        ({"service": "gateway"}, "17.6"),
        ({"service": "orders"}, "14.2"),
        ({"service": "payments"}, "0"),
        ({"service": "inventory"}, "17.4"),
    ),
    "errors": _vector(({"service": "orders"}, "1.42"), ({"service": "gateway"}, "0")),
    "p95_ms": _vector(
        ({"service": "gateway"}, "245.5"),
        ({"service": "orders"}, "180"),
        ({"service": "payments"}, "NaN"),
        ({"service": "inventory"}, "+Inf"),
    ),
    "db_pool_in_use": _vector(({"service": "orders"}, "3"), ({"service": "payments"}, "1")),
    "http_edges": _vector(
        ({"service": "gateway", "target": "orders", "status": "200"}, "9"),
        ({"service": "gateway", "target": "orders", "status": "502"}, "0.5"),
        ({"service": "gateway", "target": "orders", "status": "timeout"}, "0.5"),
        ({"service": "orders", "target": "payments", "status": "409"}, "1"),
        ({"service": "orders", "target": "payments", "status": "200"}, "3"),
        ({"service": "orders", "target": "inventory", "status": "200"}, "0"),
        ({"service": "orders", "target": "inventory", "status": "error"}, "0"),
    ),
    "dependency_edges": _vector(
        ({"service": "orders", "target": "shop-db", "status": "ok"}, "27"),
        ({"service": "orders", "target": "shop-db", "status": "error"}, "3"),
        ({"service": "orders", "target": "redis", "status": "ok"}, "14"),
        ({"service": "inventory", "target": "shop-db", "status": "ok"}, "0.0001"),
    ),
    "targets_up": _vector(
        ({"service": "gateway"}, "1"),
        ({"service": "orders"}, "2"),
        ({"service": "payments"}, "1"),
        ({"service": "inventory"}, "0"),
    ),
}


def _collector(
    responses: Mapping[str, dict[str, Any]] = RESPONSES, status: int = 200
) -> tuple[PrometheusCollector, list[str]]:
    by_query = {q: name for name, q in render_queries("20s").items()}
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/query"
        query = request.url.params["query"]
        seen.append(query)
        if status != 200:
            return httpx.Response(status, text="boom")
        return httpx.Response(200, json=responses[by_query[query]])

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return PrometheusCollector(client, BASE + "/", "20s"), seen


async def test_poll_builds_service_samples() -> None:
    collector, seen = _collector()
    poll = await collector.poll(T0)
    assert poll.ts == T0
    assert sorted(seen) == sorted(render_queries("20s").values())
    assert set(poll.services) == {"gateway", "orders", "payments", "inventory"}
    orders = poll.services["orders"]
    assert orders.rps == pytest.approx(14.2)
    assert orders.p95_ms == pytest.approx(180.0)
    assert orders.error_rate == pytest.approx(0.1)
    assert orders.db_pool_in_use == 3.0
    gateway = poll.services["gateway"]
    assert gateway.error_rate == 0.0
    assert gateway.p95_ms == pytest.approx(245.5)
    assert gateway.db_pool_in_use is None
    payments = poll.services["payments"]
    assert payments.rps == 0.0
    assert payments.error_rate is None  # no traffic -> no error rate
    assert payments.p95_ms is None  # NaN -> None
    assert poll.services["inventory"].p95_ms is None  # +Inf -> None
    assert poll.services["inventory"].error_rate == 0.0
    assert poll.targets_up == {"gateway": 1, "orders": 2, "payments": 1, "inventory": 0}


async def test_poll_builds_edges_of_both_kinds() -> None:
    collector, _ = _collector()
    poll = await collector.poll(T0)
    edges = {(e.source, e.target, e.kind): e for e in poll.edges}
    assert set(edges) == {
        ("gateway", "orders", "http"),
        ("orders", "payments", "http"),
        ("orders", "shop-db", "dependency"),
        ("orders", "redis", "dependency"),
    }  # orders->inventory (0 rps) and inventory->shop-db (< 0.001 rps) are dropped
    g = edges[("gateway", "orders", "http")]
    assert g.rps == pytest.approx(10.0)
    assert g.error_rate == pytest.approx(0.1)  # 502 + timeout
    assert edges[("orders", "payments", "http")].error_rate == 0.0  # 409 is not a server error
    db = edges[("orders", "shop-db", "dependency")]
    assert db.rps == pytest.approx(30.0)
    assert db.error_rate == pytest.approx(0.1)
    assert edges[("orders", "redis", "dependency")].error_rate == 0.0


async def test_http_error_raises_collector_error() -> None:
    collector, _ = _collector(status=500)
    with pytest.raises(CollectorError):
        await collector.poll(T0)


async def test_unreachable_raises_collector_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(CollectorError):
        await PrometheusCollector(client, BASE).poll(T0)


async def test_non_success_status_raises() -> None:
    bad = dict(RESPONSES)
    bad["p95_ms"] = {"status": "error", "errorType": "bad_data", "error": "parse error"}
    collector, _ = _collector(bad)
    with pytest.raises(CollectorError):
        await collector.poll(T0)


def test_invalid_rate_window_rejected() -> None:
    with pytest.raises(ValueError):
        render_queries("20s]) or vector(1) #")


def _strip_label_values(query: str) -> str:
    return re.sub(r'"[^"]*"', '""', query)


def test_allowlist_never_reads_the_answer_key() -> None:
    """D-023: no query may reference a `shoplite_chaos_*` metric (or any chaos metric at all).

    The only place "chaos" may appear is inside a quoted label matcher value (the route exclusion).
    """
    assert QUERY_TEMPLATES
    for name, query in render_queries("20s").items():
        bare = _strip_label_values(query)
        assert "chaos" not in bare.lower(), name
        assert "shoplite_" not in bare, name
    for query in render_queries("20s").values():
        if "http_requests_total" in query or "duration_seconds_bucket" in query:
            assert "/chaos/" in query and "/health" in query and "/metrics" in query


async def test_collector_refuses_queries_outside_the_allowlist() -> None:
    collector, seen = _collector()
    with pytest.raises(CollectorError):
        await collector._query("sum(shoplite_chaos_active)")
    assert seen == []
