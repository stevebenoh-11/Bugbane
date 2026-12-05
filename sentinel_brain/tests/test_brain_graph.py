"""Dependency graph: status derivation and declared/discovered edge merge."""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from fastapi.testclient import TestClient

from sentinel_brain.catalog import ServiceSpec
from sentinel_brain.collectors.model import (
    SIGNALS,
    EdgeSample,
    ServiceHealth,
    ServiceSnapshot,
    Signal,
)
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.correlation.graph import BlastRadius, build_graph, derive_status
from sentinel_brain.tests.brain_api_support import (
    APP_SERVICES,
    INFRA,
    T0,
    catalog,
    container,
    make_app,
    make_state,
    prom_sample,
    record,
)


def _spec(name: str) -> ServiceSpec:
    spec = catalog().get(name)
    assert spec is not None
    return spec


def _snap(
    *,
    health: ServiceHealth = "healthy",
    replicas: int = 1,
    values: Mapping[Signal, float | None] | None = None,
) -> ServiceSnapshot:
    vals: dict[Signal, float | None] = dict.fromkeys(SIGNALS)
    vals.update(values or {})
    return ServiceSnapshot(
        ts=T0, service="x", values=vals, health=health, replicas=replicas, version="v1"
    )


# ---------- derive_status ----------
@pytest.mark.parametrize(
    ("snap", "expected"),
    [
        (None, "unknown"),
        (_snap(health="unknown", replicas=0), "unknown"),
        (_snap(health="down", replicas=0), "down"),
        (_snap(health="healthy", replicas=0), "down"),
        (_snap(health="unhealthy"), "degraded"),
        (_snap(health="starting"), "degraded"),
        (_snap(values={"p95_ms": 300.1, "error_rate": 0.0}), "degraded"),  # payments SLO 300 ms
        (_snap(values={"p95_ms": 100.0, "error_rate": 0.011}), "degraded"),  # SLO 1 %
        (_snap(values={"p95_ms": 300.0, "error_rate": 0.01}), "healthy"),  # at SLO is fine
        (_snap(values={"p95_ms": None, "error_rate": None}), "healthy"),  # no traffic
        (_snap(values={"p95_ms": float("nan")}), "healthy"),
    ],
)
def test_derive_status_for_app_service(snap: ServiceSnapshot | None, expected: str) -> None:
    assert derive_status(_spec("payments"), snap) == expected


@pytest.mark.parametrize(
    ("snap", "expected"),
    [
        (None, "unknown"),
        (_snap(health="unknown", replicas=0), "unknown"),
        (_snap(health="down", replicas=0), "down"),
        (_snap(health="unhealthy"), "degraded"),
        # databases have no SLO: latency/error values never degrade them
        (_snap(values={"p95_ms": 9999.0, "error_rate": 1.0}), "healthy"),
    ],
)
def test_derive_status_for_database_uses_container_health(
    snap: ServiceSnapshot | None, expected: str
) -> None:
    assert derive_status(_spec("shop-db"), snap) == expected


# ---------- build_graph ----------
def _store_with_edges(*edges: EdgeSample) -> TelemetryStore:
    store = TelemetryStore()
    record(
        store,
        T0,
        prom={
            "gateway": prom_sample("gateway"),
            "orders": prom_sample("orders"),
            "payments": prom_sample("payments", p95_ms=450.0),  # SLO 300 -> degraded
        },
        containers=[
            container("gateway"),
            container("orders", version="v2"),
            container("payments"),
            container("inventory", running=False, health="down"),
            container("shop-db"),
            container("redis", health="unhealthy"),
        ],
        edges=edges,
    )
    return store


def test_build_graph_nodes_follow_catalog_with_kinds_and_statuses() -> None:
    graph = build_graph(catalog(), _store_with_edges())
    assert [n.id for n in graph.nodes] == [*APP_SERVICES, *INFRA]
    nodes = {n.id: n for n in graph.nodes}
    assert nodes["shop-db"].kind == "database" and nodes["shop-db"].version is None
    assert nodes["redis"].kind == "cache" and nodes["redis"].criticality == "medium"
    assert nodes["gateway"].criticality == "critical" and nodes["gateway"].version == "v1"
    assert nodes["orders"].version == "v2"
    assert {n.id: n.status for n in graph.nodes} == {
        "gateway": "healthy",
        "orders": "healthy",
        "payments": "degraded",
        "inventory": "down",
        "shop-db": "healthy",
        "redis": "degraded",
    }
    assert graph.blast_radius is None


def test_build_graph_merges_declared_and_discovered_edges() -> None:
    store = _store_with_edges(
        EdgeSample("gateway", "orders", "http", 15.234, 0.0),
        # two observations of the same pair are aggregated (rps-weighted error rate)
        EdgeSample("orders", "payments", "http", 10.0, 0.1),
        EdgeSample("orders", "payments", "dependency", 30.0, 0.0),
        # undeclared dependency -> extra node
        EdgeSample("orders", "fraud-check", "http", 2.0, None),
        # below min_rps: declared edge stays declared-only, undeclared one disappears
        EdgeSample("payments", "shop-db", "dependency", 0.001, 0.0),
        EdgeSample("gateway", "ghost", "http", 0.0, None),
    )
    graph = build_graph(catalog(), store, min_rps=0.01)
    edges = {(e.source, e.target): e for e in graph.edges}

    keys = [(e.source, e.target) for e in graph.edges]
    assert keys == sorted(keys)
    assert set(keys) == set(catalog().declared_edges()) | {("orders", "fraud-check")}

    both = edges[("gateway", "orders")]
    assert (both.declared, both.discovered, both.rps, both.error_rate) == (True, True, 15.23, 0.0)

    agg = edges[("orders", "payments")]
    assert agg.rps == 40.0 and agg.error_rate == pytest.approx(0.025)

    declared_only = edges[("orders", "redis")]
    assert declared_only.declared and not declared_only.discovered
    assert declared_only.rps is None and declared_only.error_rate is None

    filtered = edges[("payments", "shop-db")]
    assert filtered.declared and not filtered.discovered and filtered.rps is None

    undeclared = edges[("orders", "fraud-check")]
    assert not undeclared.declared and undeclared.discovered and undeclared.rps == 2.0
    assert undeclared.error_rate is None

    assert [n.id for n in graph.nodes] == [*APP_SERVICES, *INFRA, "fraud-check"]
    extra = graph.nodes[-1]
    assert (extra.kind, extra.criticality, extra.status, extra.version) == (
        "service",
        "low",
        "unknown",
        None,
    )
    assert "ghost" not in {n.id for n in graph.nodes}


def test_undeclared_node_takes_status_from_store() -> None:
    store = TelemetryStore()
    record(
        store,
        T0,
        containers=[container(n) for n in (*APP_SERVICES, *INFRA)]
        + [container("fraud-check", health="starting", version="v9")],
        edges=[EdgeSample("orders", "fraud-check", "http", 1.0, 0.0)],
    )
    node = build_graph(catalog(), store).nodes[-1]
    assert (node.id, node.status, node.version) == ("fraud-check", "degraded", "v9")


def test_build_graph_on_empty_store() -> None:
    graph = build_graph(catalog(), TelemetryStore())
    assert {n.status for n in graph.nodes} == {"unknown"}
    assert len(graph.edges) == len(catalog().declared_edges())
    assert all(e.declared and not e.discovered and e.rps is None for e in graph.edges)


def test_build_graph_passes_blast_radius_through() -> None:
    br = BlastRadius(incident_id="INC-0003", root="inventory", affected=["orders", "gateway"])
    graph = build_graph(catalog(), TelemetryStore(), blast_radius=br)
    assert graph.model_dump()["blast_radius"] == {
        "incident_id": "INC-0003",
        "root": "inventory",
        "affected": ["orders", "gateway"],
    }


# ---------- GET /api/graph ----------
def test_graph_endpoint_shape() -> None:
    store = _store_with_edges(EdgeSample("gateway", "orders", "http", 15.2, 0.0))
    client = TestClient(make_app(make_state(store)))
    resp = client.get("/api/graph")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"nodes", "edges", "blast_radius"}
    assert body["blast_radius"] is None
    assert body["nodes"][4] == {
        "id": "shop-db",
        "kind": "database",
        "status": "healthy",
        "criticality": "critical",
        "version": None,
    }
    edge = next(e for e in body["edges"] if (e["source"], e["target"]) == ("gateway", "orders"))
    assert edge == {
        "source": "gateway",
        "target": "orders",
        "declared": True,
        "discovered": True,
        "rps": 15.2,
        "error_rate": 0.0,
    }
