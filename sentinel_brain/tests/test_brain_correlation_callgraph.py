"""Correlation call graph: declared deps (services.yaml) + discovered edges, hops, reachability."""

from __future__ import annotations

from sentinel_brain.catalog import Catalog, load_catalog
from sentinel_brain.collectors.model import EdgeSample, PromPoll
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.correlation.callgraph import CallGraph
from sentinel_brain.settings import DEFAULT_SERVICES_PATH
from sentinel_brain.tests.brain_api_support import T0


def _catalog() -> Catalog:
    return load_catalog(DEFAULT_SERVICES_PATH)


def _graph() -> CallGraph:
    return CallGraph.from_catalog(_catalog())


def test_nodes_and_direct_calls_from_catalog() -> None:
    graph = _graph()
    assert graph.nodes == frozenset(
        {"gateway", "orders", "payments", "inventory", "shop-db", "redis"}
    )
    assert graph.calls("gateway") == frozenset({"orders", "inventory"})
    assert graph.calls("orders") == frozenset({"payments", "inventory", "shop-db", "redis"})
    assert graph.calls("shop-db") == frozenset()
    assert graph.calls("nope") == frozenset()


def test_hops_are_undirected_shortest_paths() -> None:
    graph = _graph()
    assert graph.hops("gateway", "gateway") == 0
    assert graph.hops("gateway", "orders") == 1
    assert graph.hops("orders", "gateway") == 1
    assert graph.hops("gateway", "shop-db") == 2
    assert graph.hops("gateway", "payments") == 2
    assert graph.hops("payments", "inventory") == 2  # via shop-db or orders
    assert graph.hops("redis", "payments") == 2  # redis <- orders -> payments
    assert graph.hops("gateway", "unknown") is None
    assert graph.hops("unknown", "unknown") == 0


def test_transitive_callers_and_callees() -> None:
    graph = _graph()
    assert graph.callers_of("inventory") == frozenset({"gateway", "orders"})
    assert graph.callers_of("payments") == frozenset({"gateway", "orders"})
    assert graph.callers_of("shop-db") == frozenset({"gateway", "orders", "payments", "inventory"})
    assert graph.callers_of("gateway") == frozenset()
    assert graph.callees_of("gateway") == frozenset(
        {"orders", "inventory", "payments", "shop-db", "redis"}
    )
    assert graph.callees_of("redis") == frozenset()


def test_is_downstream_of_follows_calls() -> None:
    graph = _graph()
    assert graph.is_downstream_of("inventory", "gateway")
    assert graph.is_downstream_of("shop-db", "gateway")
    assert graph.is_downstream_of("payments", "orders")
    assert not graph.is_downstream_of("gateway", "inventory")
    assert not graph.is_downstream_of("payments", "inventory")
    assert not graph.is_downstream_of("gateway", "gateway")
    assert not graph.is_downstream_of("x", "y")


def test_disconnected_nodes_have_no_hops() -> None:
    graph = CallGraph.from_edges([("a", "b")], nodes=["c"])
    assert graph.nodes == frozenset({"a", "b", "c"})
    assert graph.hops("a", "c") is None
    assert graph.hops("b", "a") == 1


def test_cycles_and_self_edges_are_safe() -> None:
    graph = CallGraph.from_edges([("a", "b"), ("b", "a"), ("a", "a")])
    assert graph.calls("a") == frozenset({"b"})
    assert graph.callers_of("a") == frozenset({"b"})
    assert graph.callees_of("a") == frozenset({"b"})
    assert graph.is_downstream_of("a", "b")
    assert graph.is_downstream_of("b", "a")


def test_discovered_edges_are_merged_above_min_rps() -> None:
    store = TelemetryStore()
    store.record_prom(
        PromPoll(
            ts=T0,
            services={},
            edges=(
                EdgeSample("inventory", "payments", "http", rps=0.5),
                EdgeSample("gateway", "search", "http", rps=2.0),
                EdgeSample("payments", "redis", "dependency", rps=0.001),
                EdgeSample("orders", "orders", "http", rps=3.0),
            ),
        )
    )
    graph = CallGraph.from_catalog(_catalog(), store)
    assert "search" in graph.nodes
    assert graph.calls("inventory") == frozenset({"shop-db", "payments"})
    assert graph.calls("gateway") == frozenset({"orders", "inventory", "search"})
    assert "redis" not in graph.calls("payments")  # below min_rps
    assert "orders" not in graph.calls("orders")
    assert graph.hops("inventory", "payments") == 1
