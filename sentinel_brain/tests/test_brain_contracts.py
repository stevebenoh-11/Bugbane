"""Shared Phase 2 contracts: settings, catalog, telemetry store, event bus."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import CatalogError, load_catalog, parse_catalog
from sentinel_brain.collectors.model import (
    ContainerSample,
    DockerPoll,
    EdgeSample,
    PromPoll,
    PromServiceSample,
)
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.settings import DEFAULT_SERVICES_PATH, BrainSettings, SettingsError

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)


def _container(service: str, **kw: object) -> ContainerSample:
    base: dict[str, object] = {
        "service": service,
        "container": f"sentinel-{service}-1",
        "container_id": f"id-{service}",
        "version": "v1",
        "running": True,
        "health": "healthy",
        "restarts": 0,
        "cpu_pct": 10.0,
        "mem_mb": 80.0,
        "mem_pct": 31.25,
    }
    base.update(kw)
    return ContainerSample(**base)  # type: ignore[arg-type]


# ---------- settings ----------
def test_settings_defaults_and_docker_url() -> None:
    s = BrainSettings.from_env(
        {"DOCKER_HOST": "tcp://proxy:2375", "PROMETHEUS_URL": "http://p:9090/"}
    )
    assert s.docker_url == "http://proxy:2375"
    assert s.prometheus_url == "http://p:9090"
    assert s.collectors_enabled is True
    assert s.sample_interval_s == 5.0
    assert s.db_url is None


def test_settings_rejects_bad_values() -> None:
    with pytest.raises(SettingsError):
        BrainSettings.from_env({"DOCKER_HOST": "unix:///var/run/docker.sock"})
    with pytest.raises(SettingsError):
        BrainSettings.from_env({"COLLECTORS_ENABLED": "maybe"})


# ---------- catalog ----------
def test_repo_catalog_loads() -> None:
    cat = load_catalog(DEFAULT_SERVICES_PATH)
    assert [s.name for s in cat.app_services()] == ["gateway", "orders", "payments", "inventory"]
    assert ("gateway", "orders") in cat.declared_edges()
    assert ("orders", "redis") in cat.declared_edges()
    redis = cat.get("redis")
    assert redis is not None and redis.kind == "cache" and redis.slo is None


@pytest.mark.parametrize(
    "text",
    [
        "services: [{name: a, criticality: high, slo: {latency_p95_ms: 1, error_rate: 0.1},"
        " depends_on: [b]}]",  # unknown dependency
        "services: [{name: a, criticality: high}]",  # service without slo
        "services: [{name: a, kind: cache, criticality: low},"
        " {name: a, kind: cache, criticality: low}]",  # duplicate
        "services: [{name: a, kind: cache, criticality: urgent}]",
        "not: a catalog",
        "services: [",
    ],
)
def test_invalid_catalogs_rejected(text: str) -> None:
    with pytest.raises(CatalogError):
        parse_catalog(text)


# ---------- telemetry store ----------
def test_merge_combines_prom_and_docker() -> None:
    store = TelemetryStore(retention_s=60, step_s=5)
    store.record_prom(
        PromPoll(
            ts=T0,
            services={
                "orders": PromServiceSample("orders", rps=12.0, p95_ms=80.0, error_rate=0.01)
            },
            edges=(EdgeSample("orders", "payments", "http", 11.0, 0.0),),
        )
    )
    store.record_docker(
        DockerPoll(
            ts=T0,
            containers=(
                _container("orders", cpu_pct=10.0, mem_mb=80.0, mem_pct=30.0),
                _container(
                    "orders",
                    container="sentinel-orders-2",
                    cpu_pct=20.0,
                    mem_mb=90.0,
                    mem_pct=35.0,
                    health="starting",
                    restarts=1,
                ),
            ),
        )
    )
    snaps = store.merge(T0, expected=["orders", "payments"])
    o = snaps["orders"]
    assert o.get("rps") == 12.0 and o.get("p95_ms") == 80.0
    assert o.get("cpu_pct") == 15.0  # mean over replicas
    assert o.get("mem_mb") == 90.0 and o.get("mem_pct") == 35.0  # worst replica
    assert o.get("restarts") == 1.0
    assert o.replicas == 2 and o.health == "starting" and o.version == "v1"
    # expected but no container -> down, no metrics
    assert snaps["payments"].health == "down" and snaps["payments"].replicas == 0
    assert store.edges()[0].target == "payments"


def test_stale_polls_are_ignored_and_unknown_without_docker() -> None:
    store = TelemetryStore(step_s=5)
    store.record_prom(PromPoll(ts=T0, services={"orders": PromServiceSample("orders", rps=5.0)}))
    snap = store.merge(T0 + timedelta(seconds=60), expected=["orders"])["orders"]
    assert snap.get("rps") is None
    assert snap.health == "unknown"


def test_ring_buffer_retention_series_and_baseline() -> None:
    store = TelemetryStore(retention_s=50, step_s=5)  # 10 points
    for i in range(25):
        ts = T0 + timedelta(seconds=5 * i)
        store.record_prom(PromPoll(ts=ts, services={"a": PromServiceSample("a", rps=float(i % 2))}))
        store.merge(ts)
    assert len(store.snapshots("a")) == 10
    assert len(store.series("a", "rps", window_s=20)) == 4
    stats = store.baseline("a", "rps")
    assert (
        stats is not None and stats.mean == pytest.approx(0.5) and stats.std == pytest.approx(0.5)
    )
    assert store.baseline("a", "cpu_pct") is None
    assert store.latest("a") is not None and store.latest("missing") is None


# ---------- bus ----------
async def test_bus_filters_and_drops_oldest() -> None:
    bus = EventBus(clock=lambda: T0)
    ticks = bus.subscribe("telemetry.tick", maxsize=2)
    everything = bus.subscribe()
    for i in range(3):
        bus.publish("telemetry.tick", {"i": i})
    bus.publish("docker.event", {"action": "die"})
    assert ticks.dropped == 1
    first = await asyncio.wait_for(ticks.get(), 1)
    assert first.data == {"i": 1}
    assert everything.queue.qsize() == 4
    ticks.close()
    assert bus.subscriber_count == 1
