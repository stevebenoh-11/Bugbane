"""Monitor agent (BUILD_PLAN 6.2, first stage): every telemetry tick ->
detect -> persist anomalies -> correlate -> open/update incidents -> publish.

Runs on the brain's event loop, one tick at a time (a slow tick drops older ticks, never queues).
Detection and correlation are pure; this module owns the I/O (DB, bus) and the in-memory links
between the engine's anomaly keys and their database ids.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sentinel_brain.api.state import AppState
from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import Catalog
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.correlation.assess import assess
from sentinel_brain.correlation.callgraph import CallGraph
from sentinel_brain.correlation.changes import ChangeTracker
from sentinel_brain.correlation.correlator import assign
from sentinel_brain.correlation.model import AnomalyRef, IncidentRef
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.detection.engine import DetectionEngine
from sentinel_brain.detection.model import AnomalyUpdate, opens_incident

log = logging.getLogger("sentinel_brain.agents.monitor")

# An OPEN incident whose anomalies have all been closed this long resolves itself (no action taken).
SELF_RESOLVE_AFTER_S = 120.0
# States that may self-resolve (D-040, D-042). VERIFYING belongs to the Verifier (8.7).
SELF_RESOLVE_STATES = frozenset({"OPEN", "INVESTIGATING", "DIAGNOSED"})


def _dump(model: Any) -> dict[str, Any]:
    return dict(model.model_dump(mode="json"))


class MonitorAgent:
    def __init__(
        self,
        *,
        engine: DetectionEngine,
        repo: IncidentRepo,
        catalog: Catalog,
        store: TelemetryStore,
        bus: EventBus,
        state: AppState,
        tracker: ChangeTracker | None = None,
        clock: Callable[[], datetime] | None = None,
        self_resolve_after_s: float = SELF_RESOLVE_AFTER_S,
        on_incident_created: Callable[[int], None] | None = None,
    ) -> None:
        self._on_created = on_incident_created  # e.g. InvestigationAgent.schedule
        self._engine = engine
        self._repo = repo
        self._catalog = catalog
        self._store = store
        self._bus = bus
        self._state = state
        self._tracker = tracker or ChangeTracker()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._self_resolve = timedelta(seconds=self_resolve_after_s)
        self._ids: dict[tuple[str, str, str], int] = {}  # open engine key -> anomaly id
        self._event_cursor: datetime | None = None
        self._task: asyncio.Task[None] | None = None
        self.ticks = 0
        self.last_error: str | None = None

    # ---------- lifecycle ----------
    async def start(self) -> None:
        closed = await self._repo.close_all_open_anomalies(self._clock())
        if closed:
            log.info("closed %d anomalies left open by a previous run", closed)
        await self._refresh_views()
        await self._resume_investigations()
        sub = self._bus.subscribe("telemetry.tick", maxsize=2)
        self._task = asyncio.create_task(self._run(sub), name="monitor-agent")

    async def _resume_investigations(self) -> None:
        """Crash-resume (Phase 11, D-076): an incident a previous brain left OPEN, or
        INVESTIGATING before any plan, goes through `on_incident_created` again (investigation is
        idempotent per incident). INVESTIGATING with a plan is a failed verification: the
        Remediation agent re-plans it."""
        if self._on_created is None:
            return
        for incident in await self._repo.active_incidents():
            if incident.state not in ("OPEN", "INVESTIGATING"):
                continue
            plans, _, _ = await self._repo.remediation_rows(incident.id)
            if plans:
                continue
            log.info("INC-%04d %s: investigation resumed (restart)", incident.id, incident.state)
            try:
                self._on_created(incident.id)
            except Exception:
                log.exception("on_incident_created hook failed for INC-%04d", incident.id)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self, sub: Any) -> None:
        try:
            while True:
                event = await sub.get()
                try:
                    await self.on_tick(event.ts)
                    self.last_error = None
                except Exception as exc:  # one bad tick must not stop monitoring
                    self.last_error = f"{type(exc).__name__}: {exc}"
                    log.exception("monitor tick failed")
        finally:
            sub.close()

    def status(self) -> str:
        if self._task is None or self._task.done():
            return "down"
        return "degraded" if self.last_error else "ok"

    # ---------- one tick ----------
    async def on_tick(self, ts: datetime) -> None:
        self.ticks += 1
        self._observe_changes()
        updates = self._engine.process(ts, self._store)
        graph = CallGraph.from_catalog(self._catalog, self._store)
        touched: set[int] = set()
        # Close, then update, then open: a key closing and reopening in one tick stays consistent.
        order = {"closed": 0, "updated": 1, "opened": 2}
        for update in sorted(updates, key=lambda u: order[u.kind]):
            incident_id = await self._apply(update, ts, graph)
            if incident_id is not None:
                touched.add(incident_id)
        touched |= await self._self_resolve_quiet(ts)
        for incident_id in sorted(touched):
            await self._publish_incident(incident_id, "incident.updated")
        if updates or touched:
            await self._refresh_views()

    def _observe_changes(self) -> None:
        events = self._store.events(limit=500)
        fresh = [e for e in events if self._event_cursor is None or e.ts > self._event_cursor]
        for event in fresh:
            self._tracker.observe(event)
        if fresh:
            self._event_cursor = max(e.ts for e in fresh)
        # After the events: a version first seen running becomes the baseline for version changes.
        for name in self._store.services():
            snap = self._store.latest(name)
            if snap is not None:
                self._tracker.seed(name, snap.version)

    async def _apply(self, update: AnomalyUpdate, ts: datetime, graph: CallGraph) -> int | None:
        c = update.candidate
        if update.kind == "opened":
            ref = await self._repo.open_anomaly(c, update.started_at)
            self._ids[c.key] = ref.id
            await self._publish_anomaly(ref.id)
            return await self._correlate(ref, ts, graph, new=True)
        anomaly_id = self._ids.get(c.key)
        if anomaly_id is None:  # opened before a brain restart; nothing to update
            return None
        if update.kind == "updated":
            ref = await self._repo.update_anomaly(anomaly_id, c)
            return await self._correlate(ref, ts, graph, new=False)
        ref = await self._repo.close_anomaly(anomaly_id, update.ended_at or ts)
        del self._ids[c.key]
        return await self._incident_of(ref.id)

    async def _correlate(
        self, ref: AnomalyRef, ts: datetime, graph: CallGraph, *, new: bool
    ) -> int | None:
        incidents = await self._repo.active_incidents()
        current = next((i for i in incidents if any(a.id == ref.id for a in i.anomalies)), None)
        if current is not None:  # already attached: severity/score changed -> reassess
            await self._reassess(current, ts, graph)
            return current.id
        target_id = assign(ref, incidents, graph, now=ts)
        if target_id is not None:
            target = next(i for i in incidents if i.id == target_id)
            await self._repo.attach_anomaly(target_id, ref.id, ts)
            await self._reassess(target, ts, graph, extra=(ref,))
            return target_id
        if not opens_incident(ref.severity):
            return None  # below the incident threshold and nothing to join: recorded only
        assessment = assess([ref], graph, self._catalog, self._tracker.recent(ts), now=ts)
        mttd = max(0.0, (ts - ref.started_at).total_seconds())
        incident = await self._repo.create_incident(assessment, [ref.id], ts, mttd)
        log.info("incident INC-%04d opened: %s", incident.id, assessment.title)
        await self._publish_incident(incident.id, "incident.created")
        if self._on_created is not None:
            try:
                self._on_created(incident.id)
            except Exception:
                log.exception("on_incident_created hook failed for INC-%04d", incident.id)
        return None if new else incident.id  # created is published; no extra "updated"

    async def _reassess(
        self,
        incident: IncidentRef,
        ts: datetime,
        graph: CallGraph,
        extra: Sequence[AnomalyRef] = (),
    ) -> None:
        anomalies = [*incident.anomalies, *extra]
        assessment = assess(anomalies, graph, self._catalog, self._tracker.recent(ts), now=ts)
        await self._repo.save_assessment(incident.id, assessment)

    async def _incident_of(self, anomaly_id: int) -> int | None:
        for incident in await self._repo.active_incidents():
            if any(a.id == anomaly_id for a in incident.anomalies):
                return incident.id
        return None

    async def _self_resolve_quiet(self, ts: datetime) -> set[int]:
        resolved: set[int] = set()
        for incident in await self._repo.active_incidents():
            if incident.state not in SELF_RESOLVE_STATES or not incident.anomalies:
                continue
            if any(a.ended_at is None for a in incident.anomalies):
                continue
            last_end = max(a.ended_at for a in incident.anomalies if a.ended_at is not None)
            if ts - last_end >= self._self_resolve:
                await self._repo.transition(
                    incident.id, "RESOLVED", ts, "symptoms cleared without action"
                )
                resolved.add(incident.id)
        return resolved

    # ---------- publishing / views ----------
    async def _publish_anomaly(self, anomaly_id: int) -> None:
        out = await self._repo.anomaly_out(anomaly_id)
        if out is not None:
            self._bus.publish("anomaly.new", _dump(out))

    async def _publish_incident(self, incident_id: int, type_: str) -> None:
        summary = await self._repo.incident_summary(incident_id)
        if summary is not None:
            self._bus.publish(type_, _dump(summary))

    async def _refresh_views(self) -> None:
        self._state.open_incident_by_service = await self._repo.open_incident_index()
        self._state.blast_radius = await self._repo.top_blast_radius()
