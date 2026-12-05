"""CollectorRunner with fake collectors: store writes, bus events, isolation and status."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import pytest

from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import load_catalog
from sentinel_brain.collectors.model import (
    ContainerSample,
    DockerEvent,
    DockerPoll,
    LogTemplateHit,
    PromPoll,
    PromServiceSample,
)
from sentinel_brain.collectors.prometheus import CollectorError
from sentinel_brain.collectors.runner import CollectorRunner, build_runner
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.settings import DEFAULT_SERVICES_PATH, BrainSettings

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
SETTINGS = BrainSettings.from_env({"SAMPLE_INTERVAL_S": "0.05"})
CATALOG = load_catalog(DEFAULT_SERVICES_PATH)


def sample(service: str) -> ContainerSample:
    return ContainerSample(
        service=service,
        container=f"sentinel-{service}-1",
        container_id=f"id-{service}",
        version="v1",
        running=True,
        health="healthy",
        restarts=0,
        cpu_pct=12.0,
        mem_mb=80.0,
        mem_pct=31.25,
    )


class FakeProm:
    def __init__(self) -> None:
        self.fail = False
        self.calls = 0

    async def poll(self, now: datetime) -> PromPoll:
        self.calls += 1
        if self.fail:
            raise CollectorError("prometheus down")
        return PromPoll(
            ts=now,
            services={"orders": PromServiceSample("orders", rps=14.0, p95_ms=120.0)},
        )


class FakeStats:
    def __init__(self) -> None:
        self.fail = False

    async def poll(self, now: datetime) -> DockerPoll:
        if self.fail:
            raise CollectorError("proxy down")
        names = ("gateway", "orders", "payments", "inventory")
        return DockerPoll(ts=now, containers=tuple(sample(n) for n in names))


class FakeEvents:
    def __init__(self) -> None:
        self.connected = False
        self.consecutive_failures = 0
        self.started = asyncio.Event()

    async def run(self) -> None:
        self.connected = True
        self.started.set()
        await asyncio.Event().wait()


class FakeLogs:
    def __init__(self) -> None:
        self.failing = 0
        self.synced: list[list[str]] = []
        self.stopped = False

    async def sync(self, containers: Iterable[ContainerSample]) -> None:
        self.synced.append([c.container for c in containers])

    async def stop(self) -> None:
        self.stopped = True


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=5)
        return self.now


def make() -> tuple[CollectorRunner, TelemetryStore, EventBus, FakeProm, FakeStats, FakeLogs]:
    store, bus = TelemetryStore(), EventBus()
    prom, stats, logs = FakeProm(), FakeStats(), FakeLogs()
    runner = CollectorRunner(
        SETTINGS, CATALOG, store, bus, prom, stats, FakeEvents(), logs, clock=Clock()
    )
    return runner, store, bus, prom, stats, logs


async def test_sample_once_fills_store_and_ticks() -> None:
    runner, store, bus, _, _, logs = make()
    sub = bus.subscribe("telemetry.tick")
    assert runner.status() == {
        "prometheus": "unknown",
        "docker": "unknown",
        "events": "unknown",
        "logs": "unknown",
    }
    await runner.sample_once()
    snap = store.latest("orders")
    assert snap is not None
    assert snap.get("rps") == 14.0
    assert snap.get("cpu_pct") == 12.0
    assert snap.health == "healthy"
    assert store.latest("payments") is not None
    assert sub.queue.qsize() == 1
    assert logs.synced == [
        [f"sentinel-{n}-1" for n in ("gateway", "orders", "payments", "inventory")]
    ]
    st = runner.status()
    assert st["prometheus"] == st["docker"] == st["logs"] == "ok"


async def test_prometheus_failure_is_isolated() -> None:
    runner, store, bus, prom, _, _ = make()
    sub = bus.subscribe("telemetry.tick")
    prom.fail = True
    await runner.sample_once()
    assert sub.queue.qsize() == 1  # tick still published
    snap = store.latest("orders")
    assert snap is not None
    assert snap.get("rps") is None  # no Prometheus data ...
    assert snap.get("cpu_pct") == 12.0  # ... but Docker data is there
    assert runner.status()["prometheus"] == "degraded"
    assert runner.status()["docker"] == "ok"
    await runner.sample_once()
    assert runner.status()["prometheus"] == "degraded"
    await runner.sample_once()
    assert runner.status()["prometheus"] == "down"
    prom.fail = False
    await runner.sample_once()
    assert runner.status()["prometheus"] == "ok"


async def test_docker_failure_skips_log_sync() -> None:
    runner, store, _bus, _, stats, logs = make()
    stats.fail = True
    await runner.sample_once()
    assert logs.synced == []
    assert runner.status()["docker"] == "degraded"
    assert runner.status()["logs"] == "unknown"
    snap = store.latest("orders")
    assert snap is not None and snap.get("rps") == 14.0


async def test_log_hit_publishing_rule() -> None:
    runner, store, bus, *_ = make()
    sub = bus.subscribe("log.template")

    def hit(level: str, is_new: bool, tid: int = 1) -> LogTemplateHit:
        return LogTemplateHit(
            ts=T0,
            service="orders",
            template_id=tid,
            template="timeout after <DURATION>",
            level=level,
            is_new=is_new,
            count=1,
            example="timeout after 2003 ms",
        )

    runner.handle_log_hit(hit("INFO", True))  # new -> published
    runner.handle_log_hit(hit("INFO", False))  # repeat INFO -> not published
    runner.handle_log_hit(hit("WARNING", False))  # repeat WARNING -> not published
    runner.handle_log_hit(hit("ERROR", False))  # ERROR -> always published
    runner.handle_log_hit(hit("CRITICAL", False, tid=2))
    assert len(store.log_hits()) == 5
    published = [sub.queue.get_nowait() for _ in range(sub.queue.qsize())]
    assert [(e.data["level"], e.data["is_new"]) for e in published] == [
        ("INFO", True),
        ("ERROR", False),
        ("CRITICAL", False),
    ]
    assert published[0].data["template"] == "timeout after <DURATION>"


async def test_handle_event_records_and_publishes_json_safe() -> None:
    runner, store, bus, *_ = make()
    sub = bus.subscribe("docker.event")
    ev = DockerEvent(
        ts=T0,
        service="orders",
        container="sentinel-orders-1",
        action="die",
        exit_code=137,
        attributes={"exitCode": "137"},
    )
    runner.handle_event(ev)
    assert store.events() == [ev]
    data = sub.queue.get_nowait().data
    assert data == {
        "ts": T0.isoformat(),
        "service": "orders",
        "container": "sentinel-orders-1",
        "action": "die",
        "exit_code": 137,
        "attributes": {"exitCode": "137"},
    }


async def test_start_and_stop_loops() -> None:
    store, bus = TelemetryStore(), EventBus()
    events, logs = FakeEvents(), FakeLogs()
    runner = CollectorRunner(SETTINGS, CATALOG, store, bus, FakeProm(), FakeStats(), events, logs)
    sub = bus.subscribe("telemetry.tick")
    await runner.start()
    await asyncio.wait_for(events.started.wait(), 2)
    await asyncio.wait_for(sub.get(), 2)
    await asyncio.wait_for(sub.get(), 2)  # the loop keeps ticking
    assert runner.status()["events"] == "ok"
    await runner.stop()
    assert logs.stopped
    await runner.aclose()


async def test_build_runner_wires_real_collectors() -> None:
    runner = build_runner(SETTINGS, CATALOG, TelemetryStore(), EventBus())
    assert runner.status()["prometheus"] == "unknown"
    await runner.aclose()


@pytest.mark.parametrize("failures", [1, 2])
async def test_events_status_degraded_then_down(failures: int) -> None:
    store, bus = TelemetryStore(), EventBus()
    events = FakeEvents()
    runner = CollectorRunner(
        SETTINGS, CATALOG, store, bus, FakeProm(), FakeStats(), events, FakeLogs()
    )
    runner._events_started = True
    events.consecutive_failures = failures
    assert runner.status()["events"] == "degraded"
    events.consecutive_failures = 3
    assert runner.status()["events"] == "down"
