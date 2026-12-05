"""Monitor agent end to end (no Docker).

Synthetic telemetry -> real DetectionEngine (repo config) -> real correlation -> IncidentRepo on
SQLite -> bus events and AppState views.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from pathlib import Path

from sentinel_brain.agents.monitor import MonitorAgent
from sentinel_brain.api.state import AppState
from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import load_catalog
from sentinel_brain.collectors.model import (
    ContainerSample,
    DockerPoll,
    EdgeSample,
    PromPoll,
    PromServiceSample,
)
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.detection.config import load_detection_config
from sentinel_brain.detection.engine import DetectionEngine
from sentinel_brain.settings import DEFAULT_DETECTION_PATH, DEFAULT_SERVICES_PATH, BrainSettings
from sentinel_brain.tests.incidents_support import T0, migrated_repo

APPS = ("gateway", "orders", "payments", "inventory")
BASE_P95 = {"gateway": 40.0, "orders": 30.0, "payments": 5.0, "inventory": 5.0}
EDGES = (
    EdgeSample("gateway", "orders", "http", 16.0, 0.0),
    EdgeSample("gateway", "inventory", "http", 4.0, 0.0),
    EdgeSample("orders", "payments", "http", 16.0, 0.0),
    EdgeSample("orders", "inventory", "http", 16.0, 0.0),
)


class World:
    """Feeds one synthetic 5 s tick at a time into a TelemetryStore."""

    def __init__(self, seed: int = 7) -> None:
        self.rng = random.Random(seed)  # noqa: S311 - simulated telemetry noise, not security
        self.store = TelemetryStore(step_s=5)
        self.p95_override: dict[str, float] = {}
        self.t = 0

    def tick(self) -> None:
        ts = T0 + timedelta(seconds=5 * self.t)
        self.t += 1
        services = {}
        for s in APPS:
            p95 = self.p95_override.get(s, BASE_P95[s] * self.rng.uniform(0.9, 1.1))
            services[s] = PromServiceSample(
                s,
                rps=20.0 * self.rng.uniform(0.85, 1.15),
                p95_ms=p95,
                error_rate=0.0,
                db_pool_in_use=0.0,
            )
        containers = tuple(
            ContainerSample(
                service=s,
                container=f"sentinel-{s}-1",
                container_id=f"id-{s}",
                version="v1",
                running=True,
                health="healthy",
                restarts=0,
                cpu_pct=8.0 * self.rng.uniform(0.8, 1.2),
                mem_mb=60.0 + self.rng.uniform(-1, 1),
                mem_pct=23.4,
            )
            for s in APPS
        )
        self.store.record_prom(PromPoll(ts=ts, services=services, edges=EDGES))
        self.store.record_docker(DockerPoll(ts=ts, containers=containers))
        self.store.merge(ts, expected=APPS)

    @property
    def now(self) -> datetime:
        return T0 + timedelta(seconds=5 * (self.t - 1))


async def test_s5_cascade_opens_exactly_one_incident_rooted_at_inventory(tmp_path: Path) -> None:
    catalog = load_catalog(DEFAULT_SERVICES_PATH)
    world = World()
    bus = EventBus(clock=lambda: world.now)
    events = bus.subscribe()
    state = AppState(
        settings=BrainSettings.from_env({}), catalog=catalog, store=world.store, bus=bus
    )
    engine = DetectionEngine(load_detection_config(DEFAULT_DETECTION_PATH), catalog)
    async with migrated_repo(tmp_path) as repo:
        monitor = MonitorAgent(
            engine=engine, repo=repo, catalog=catalog, store=world.store, bus=bus, state=state
        )

        async def step(n: int) -> None:
            for _ in range(n):
                world.tick()
                await monitor.on_tick(world.now)

        await step(48)  # 4 min of normal traffic: warm-up done, nothing detected
        incidents, total = await repo.list_incidents(
            states=None, sort="opened_at", limit=50, offset=0
        )
        assert total == 0

        # S5: inventory slows to 800 ms, then the cascade reaches orders and gateway.
        world.p95_override["inventory"] = 812.0
        await step(2)
        world.p95_override["orders"] = 905.0
        await step(1)
        world.p95_override["gateway"] = 960.0
        await step(9)

        incidents, total = await repo.list_incidents(
            states=None, sort="opened_at", limit=50, offset=0
        )
        assert total == 1
        inc = incidents[0]
        assert inc.root_service == "inventory"
        assert set(inc.affected_services) >= {"inventory", "orders", "gateway"}
        assert inc.state == "OPEN"
        detail = await repo.incident_detail(int(inc.id.split("-")[1]))
        assert detail is not None
        assert detail.root_candidates[0].service == "inventory"
        assert {a.service for a in detail.anomalies} >= {"inventory", "orders", "gateway"}
        assert state.open_incident_by_service.get("inventory") == inc.id
        assert state.blast_radius is not None and state.blast_radius.root == "inventory"

        types = []
        while not events.queue.empty():
            types.append(events.queue.get_nowait().type)
        assert types.count("incident.created") == 1
        assert types.count("anomaly.new") >= 3

        # Recovery: symptoms clear, anomalies close, the incident resolves itself after 120 s.
        world.p95_override.clear()
        await step(60)
        summary = await repo.incident_summary(int(inc.id.split("-")[1]))
        assert summary is not None
        assert summary.state == "RESOLVED"
        assert summary.mttr_s is not None and summary.mttr_s > 0
        assert state.open_incident_by_service == {}
        _, total = await repo.list_incidents(states=None, sort="opened_at", limit=50, offset=0)
        assert total == 1


async def test_start_closes_anomalies_left_open_by_a_previous_run(tmp_path: Path) -> None:
    from sentinel_brain.tests.incidents_support import candidate

    catalog = load_catalog(DEFAULT_SERVICES_PATH)
    world = World()
    bus = EventBus()
    state = AppState(
        settings=BrainSettings.from_env({}), catalog=catalog, store=world.store, bus=bus
    )
    engine = DetectionEngine(load_detection_config(DEFAULT_DETECTION_PATH), catalog)
    async with migrated_repo(tmp_path) as repo:
        await repo.open_anomaly(candidate(), T0)
        monitor = MonitorAgent(
            engine=engine, repo=repo, catalog=catalog, store=world.store, bus=bus, state=state
        )
        await monitor.start()
        try:
            items, _ = await repo.list_anomalies(open_only=True, service=None, limit=50, offset=0)
            assert items == []
            assert monitor.status() == "ok"
        finally:
            await monitor.stop()
        assert monitor.status() == "down"


async def test_verifying_incident_resolves_once_symptoms_stay_quiet(tmp_path: Path) -> None:
    """D-046 interim verification: a remediated (VERIFYING) incident resolves after 120 s quiet."""
    catalog = load_catalog(DEFAULT_SERVICES_PATH)
    world = World()
    bus = EventBus(clock=lambda: world.now)
    state = AppState(
        settings=BrainSettings.from_env({}), catalog=catalog, store=world.store, bus=bus
    )
    engine = DetectionEngine(load_detection_config(DEFAULT_DETECTION_PATH), catalog)
    async with migrated_repo(tmp_path) as repo:
        monitor = MonitorAgent(
            engine=engine, repo=repo, catalog=catalog, store=world.store, bus=bus, state=state
        )

        async def step(n: int) -> None:
            for _ in range(n):
                world.tick()
                await monitor.on_tick(world.now)

        await step(48)
        world.p95_override["inventory"] = 812.0
        await step(6)
        incidents, total = await repo.list_incidents(
            states=None, sort="opened_at", limit=50, offset=0
        )
        assert total == 1
        pk = int(incidents[0].id.split("-")[1])
        for to in ("INVESTIGATING", "DIAGNOSED", "REMEDIATING", "VERIFYING"):
            await repo.transition(pk, to, world.now, f"test: {to}")

        world.p95_override.clear()
        await step(60)
        assert monitor.last_error is None
        detail = await repo.incident_detail(pk)
        assert detail is not None
        assert detail.state == "RESOLVED"
        assert detail.timeline[-1].message == (
            "verified: symptoms quiet for 120 s after remediation"
        )
