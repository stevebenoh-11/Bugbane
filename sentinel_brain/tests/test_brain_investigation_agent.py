"""Investigation agent end to end (no Docker, no network).

Synthetic S5 telemetry -> Monitor (real detection + correlation, SQLite repo) -> incident ->
InvestigationAgent with each LLM mode: `mock` (LLM RCA from fixtures), `none` (fallback, degraded),
`broken` (provider outage -> fallback, degraded). Checks state, RCA, evidence, trace, llm_calls.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sentinel_brain.agents.investigation import InvestigationAgent
from sentinel_brain.agents.monitor import MonitorAgent
from sentinel_brain.api.state import AppState
from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import load_catalog
from sentinel_brain.correlation.changes import ChangeTracker
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.detection.config import load_detection_config
from sentinel_brain.detection.engine import DetectionEngine
from sentinel_brain.investigation.trace import RepoTraceSink
from sentinel_brain.llm.factory import build_gateway
from sentinel_brain.llm.gateway import LLMCallRecord
from sentinel_brain.settings import DEFAULT_DETECTION_PATH, DEFAULT_SERVICES_PATH, BrainSettings
from sentinel_brain.tests.incidents_support import migrated_repo
from sentinel_brain.tests.test_brain_monitor import World


async def _s5_incident(
    repo: IncidentRepo, world: World, bus: EventBus, settings: BrainSettings, *, via_hook: bool
) -> tuple[int, InvestigationAgent]:
    catalog = load_catalog(DEFAULT_SERVICES_PATH)
    state = AppState(settings=settings, catalog=catalog, store=world.store, bus=bus)
    records: list[LLMCallRecord] = []

    async def record(rec: LLMCallRecord) -> None:
        records.append(rec)
        await repo.record_llm_call(rec, world.now)

    gateway = build_gateway(settings, recorder=record)
    tracker = ChangeTracker()
    agent = InvestigationAgent(
        gateway=gateway,
        repo=repo,
        catalog=catalog,
        store=world.store,
        bus=bus,
        tracker=tracker,
        trace=RepoTraceSink(repo, bus),
        clock=lambda: world.now,
        settle_s=0.0,
    )
    monitor = MonitorAgent(
        engine=DetectionEngine(load_detection_config(DEFAULT_DETECTION_PATH), catalog),
        repo=repo,
        catalog=catalog,
        store=world.store,
        bus=bus,
        state=state,
        tracker=tracker,
        on_incident_created=agent.schedule if via_hook else None,
    )

    async def step(n: int) -> None:
        for _ in range(n):
            world.tick()
            await monitor.on_tick(world.now)

    await step(48)  # warm-up
    world.p95_override["inventory"] = 812.0
    await step(2)
    world.p95_override["orders"] = 905.0
    await step(1)
    world.p95_override["gateway"] = 960.0
    await step(4)
    incidents, total = await repo.list_incidents(states=None, sort="opened_at", limit=5, offset=0)
    assert total == 1
    incident_id = int(incidents[0].id.split("-")[1])
    if via_hook:
        await agent.wait_idle()
    else:
        await agent.investigate(incident_id)
    return incident_id, agent


@pytest.mark.parametrize(
    ("provider", "degraded"),
    [("mock", False), ("none", True), ("broken", True)],
)
async def test_s5_investigation_produces_rca(tmp_path: Path, provider: str, degraded: bool) -> None:
    world = World()
    bus = EventBus(clock=lambda: world.now)
    events = bus.subscribe()
    settings = BrainSettings.from_env({"LLM_PROVIDER": provider})
    async with migrated_repo(tmp_path) as repo:
        incident_id, agent = await _s5_incident(repo, world, bus, settings, via_hook=False)

        detail = await repo.incident_detail(incident_id)
        assert detail is not None
        assert detail.state == "DIAGNOSED"
        assert detail.rca_status == "CONCLUSIVE"
        assert detail.degraded_mode is degraded
        assert agent.degraded_mode is degraded
        top = detail.hypotheses[0]
        assert top["root_service"] == "inventory"
        assert top["category"] == "dependency_failure"
        assert top["status"] == "accepted"
        assert len(detail.evidence) >= 3
        assert {e["kind"] for e in detail.evidence} >= {"metric", "graph"}
        kinds = [t.kind for t in detail.timeline]
        assert "investigating" in kinds and "diagnosed" in kinds

        items, total = await repo.list_trace(incident_id, limit=200, offset=0)
        steps = [i["step"] for i in items]
        assert total == len(items) > 0
        assert steps[0] == "precollect"
        if degraded:
            assert "fallback" in steps
            assert detail.tokens_used == 0
        else:
            assert "fallback" not in steps
            assert any(s.startswith("tool_call:") for s in steps)
            assert "llm:rca" in steps
            assert detail.tokens_used > 0

        types = []
        while not events.queue.empty():
            types.append(events.queue.get_nowait().type)
        assert "agent.trace" in types
        assert "incident.updated" in types


async def test_hook_schedules_investigation_once(tmp_path: Path) -> None:
    world = World()
    bus = EventBus(clock=lambda: world.now)
    settings = BrainSettings.from_env({"LLM_PROVIDER": "none"})
    async with migrated_repo(tmp_path) as repo:
        incident_id, agent = await _s5_incident(repo, world, bus, settings, via_hook=True)
        summary = await repo.incident_summary(incident_id)
        assert summary is not None
        assert summary.state == "DIAGNOSED"
        assert agent.completed == 1
        agent.schedule(incident_id)  # already diagnosed: a no-op, nothing re-collected
        await agent.wait_idle()
        assert agent.last_error is None
        assert agent.completed == 1
        await agent.stop()
