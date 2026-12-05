"""Investigation agent (BUILD_PLAN 6.2 stages 2-3, 8.4, 8.5): incident -> evidence -> RCA.

On `incident.created` the Monitor calls `schedule(incident_id)`. After a short settle delay (cascade
anomalies keep joining for a few ticks) one task per incident runs:

  OPEN -> INVESTIGATING
  deterministic pre-collection           (evidence even if the LLM is down)
  Investigator: bounded LLM tool loop    (<= 8 tool calls, <= 90 s)
  Diagnoser: LLM RCA + Grounding Verifier + confidence
  on any LLM failure -> deterministic fallback RCA, degraded_mode = true
  -> DIAGNOSED (an INCONCLUSIVE result is escalated on the timeline; no action is ever automatic)

Every step is traced (`agent.trace`), every LLM call is recorded (`llm_calls`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import Catalog
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.correlation.assess import assess
from sentinel_brain.correlation.callgraph import CallGraph
from sentinel_brain.correlation.changes import ChangeTracker
from sentinel_brain.correlation.model import IncidentRef
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.investigation.diagnoser import Diagnoser
from sentinel_brain.investigation.fallback import fallback_diagnosis
from sentinel_brain.investigation.investigator import Investigator
from sentinel_brain.investigation.model import (
    Diagnosis,
    EvidenceItem,
    InvestigationContext,
    TraceSink,
    TraceStep,
)
from sentinel_brain.investigation.precollect import build_inventory, precollect
from sentinel_brain.investigation.tools import InvestigationTools
from sentinel_brain.llm.gateway import LLMGateway
from sentinel_brain.llm.provider import LLMError, LLMUnavailable

log = logging.getLogger("sentinel_brain.agents.investigation")

SETTLE_S = 20.0  # let cascade anomalies join before collecting evidence
CHANGE_WINDOW_S = 1800.0  # deploys/restarts considered: last 30 min (8.4)
MAX_CONCURRENT = 2


class InvestigationAgent:
    def __init__(
        self,
        *,
        gateway: LLMGateway,
        repo: IncidentRepo,
        catalog: Catalog,
        store: TelemetryStore,
        bus: EventBus,
        tracker: ChangeTracker,
        trace: TraceSink,
        clock: Callable[[], datetime] | None = None,
        settle_s: float = SETTLE_S,
        max_tool_calls: int = 8,
        max_wall_s: float = 90.0,
        on_diagnosed: Callable[[int], None] | None = None,
    ) -> None:
        self._gateway = gateway
        # Phase 5: the Remediation agent plans for CONCLUSIVE diagnoses (never for INCONCLUSIVE).
        self.on_diagnosed = on_diagnosed
        self._repo = repo
        self._catalog = catalog
        self._store = store
        self._bus = bus
        self._tracker = tracker
        self._trace = trace
        self._clock = clock or (lambda: datetime.now(UTC))
        self._settle_s = settle_s
        self._max_tool_calls = max_tool_calls
        self._max_wall_s = max_wall_s
        self._tasks: dict[int, asyncio.Task[Diagnosis | None]] = {}
        self._sem = asyncio.Semaphore(MAX_CONCURRENT)
        self.completed = 0
        self.last_error: str | None = None
        self.last_degraded: bool = False

    # ---------- lifecycle ----------
    def schedule(self, incident_id: int) -> None:
        """Start investigating `incident_id` unless it already is (idempotent)."""
        task = self._tasks.get(incident_id)
        if task is not None and not task.done():
            return
        self._tasks[incident_id] = asyncio.create_task(
            self._run(incident_id), name=f"investigate-INC-{incident_id:04d}"
        )

    async def stop(self) -> None:
        tasks = [t for t in self._tasks.values() if not t.done()]
        for t in tasks:
            t.cancel()
        for t in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks.clear()

    async def wait_idle(self) -> None:
        """Test helper: wait for every scheduled investigation to finish."""
        while pending := [t for t in self._tasks.values() if not t.done()]:
            await asyncio.gather(*pending, return_exceptions=True)

    @property
    def degraded_mode(self) -> bool:
        """True when RCA runs (or would run) on the deterministic fallback."""
        return self._gateway.status != "ok" or self.last_degraded

    async def _run(self, incident_id: int) -> Diagnosis | None:
        try:
            if self._settle_s > 0:
                await asyncio.sleep(self._settle_s)
            async with self._sem:
                diagnosis = await self.investigate(incident_id)
            self.last_error = None
            return diagnosis
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # an investigation failure must never take the brain down
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.exception("investigation of INC-%04d failed", incident_id)
            return None

    # ---------- one investigation ----------
    async def investigate(self, incident_id: int) -> Diagnosis | None:
        incident = await self._active(incident_id)
        if incident is None or incident.state not in ("OPEN", "INVESTIGATING"):
            return None  # resolved, gone, or already diagnosed: nothing to do
        now = self._clock()
        if incident.state == "OPEN":
            await self._repo.transition(
                incident_id, "INVESTIGATING", now, "Investigation started", kind="investigating"
            )
            await self._publish(incident_id)
        ctx = await self._context(incident, now)
        top = ctx.assessment.root_candidates[0].service if ctx.assessment.root_candidates else "-"
        log.info(
            "INC-%04d investigating: candidate %s (%s), %d anomalies",
            incident_id,
            top,
            ctx.assessment.category,
            len(ctx.anomalies),
        )

        # 1. deterministic pre-collection
        t0 = asyncio.get_running_loop().time()
        drafts = precollect(ctx, self._store, self._catalog)
        evidence: list[EvidenceItem] = await self._repo.add_evidence(incident_id, drafts)
        kinds = sorted({e.kind for e in evidence})
        await self._step(
            incident_id,
            TraceStep(
                agent="investigator",
                step="precollect",
                input_summary=f"{len(ctx.anomalies)} anomalies, {len(ctx.changes)} recent changes",
                output_summary=(
                    f"{len(evidence)} evidence items ({', '.join(kinds)})"
                    + (f" {evidence[0].ref}..{evidence[-1].ref}" if evidence else "")
                ),
                duration_ms=(asyncio.get_running_loop().time() - t0) * 1000,
            ),
        )

        # 2-3. LLM investigation + diagnosis, or the deterministic fallback
        diagnosis = await self._diagnose(ctx, evidence)

        # 4. persist + transition
        await self._repo.save_diagnosis(incident_id, diagnosis)
        self.last_degraded = diagnosis.degraded_mode
        self.completed += 1
        await self._finish(incident_id, diagnosis)
        return diagnosis

    async def _diagnose(self, ctx: InvestigationContext, evidence: list[EvidenceItem]) -> Diagnosis:
        incident_id = ctx.incident_id
        if self._gateway.status != "ok":
            reason = self._gateway.degraded_reason or "disabled"
            return await self._fallback(ctx, evidence, reason)
        investigator = Investigator(
            self._gateway,
            InvestigationTools(self._store, self._catalog, ctx),
            self._repo,
            self._trace,
            max_tool_calls=self._max_tool_calls,
            max_wall_s=self._max_wall_s,
        )
        result = await investigator.run(ctx, evidence)
        evidence = [*evidence, *result.evidence]
        if result.stopped == "llm_error":
            return await self._fallback(ctx, evidence, f"investigator: {result.error}")
        try:
            diagnosis = await Diagnoser(self._gateway, self._trace).diagnose(
                ctx, evidence, result.notes
            )
        except LLMUnavailable as exc:
            return await self._fallback(ctx, evidence, exc.reason)
        except LLMError as exc:
            return await self._fallback(ctx, evidence, f"diagnoser: {type(exc).__name__}: {exc}")
        log.info(
            "INC-%04d diagnosed by LLM: %s (%s) confidence %.2f, %d tool calls, $%.4f",
            incident_id,
            diagnosis.top.root_service if diagnosis.top else "-",
            diagnosis.top.category if diagnosis.top else "-",
            diagnosis.top.final_confidence if diagnosis.top else 0.0,
            result.tool_calls,
            diagnosis.cost_usd + result.cost_usd,
        )
        return diagnosis

    async def _fallback(
        self, ctx: InvestigationContext, evidence: list[EvidenceItem], reason: str
    ) -> Diagnosis:
        t0 = asyncio.get_running_loop().time()
        diagnosis = fallback_diagnosis(ctx, evidence, reason=reason)
        top = diagnosis.top
        await self._step(
            ctx.incident_id,
            TraceStep(
                agent="diagnoser",
                step="fallback",
                input_summary=f"LLM unavailable ({reason}); {len(evidence)} evidence items",
                output_summary=(
                    f"deterministic RCA: {top.root_service} {top.category} "
                    f"confidence {top.final_confidence:.2f}"
                    if top
                    else "no hypothesis"
                ),
                duration_ms=(asyncio.get_running_loop().time() - t0) * 1000,
            ),
        )
        log.info(
            "INC-%04d diagnosed by fallback (%s): %s (%s)",
            ctx.incident_id,
            reason,
            top.root_service if top else "-",
            top.category if top else "-",
        )
        return diagnosis

    async def _finish(self, incident_id: int, d: Diagnosis) -> None:
        incident = await self._active(incident_id)
        now = self._clock()
        top = d.top
        if incident is None or top is None:
            await self._publish(incident_id)
            return
        mode = " [degraded: deterministic fallback]" if d.degraded_mode else ""
        message = (
            f"RCA {d.rca_status}: {top.root_service} {top.category} "
            f"(confidence {top.final_confidence:.2f}){mode}"
        )
        if incident.state == "INVESTIGATING":
            await self._repo.transition(incident_id, "DIAGNOSED", now, message, kind="diagnosed")
        else:
            await self._repo.add_timeline(incident_id, now, "diagnosed", message)
        if d.rca_status == "INCONCLUSIVE":
            missing = "; ".join(d.missing_information) or "more evidence"
            await self._repo.add_timeline(
                incident_id,
                now,
                "escalated",
                f"RCA inconclusive: escalated to on-call, no automatic action (needs: {missing})",
            )
        await self._publish(incident_id)
        if d.rca_status == "CONCLUSIVE" and self.on_diagnosed is not None:
            try:
                self.on_diagnosed(incident_id)
            except Exception:
                log.exception("INC-%04d: on_diagnosed hook failed", incident_id)

    # ---------- helpers ----------
    async def _active(self, incident_id: int) -> IncidentRef | None:
        for incident in await self._repo.active_incidents():
            if incident.id == incident_id:
                return incident
        return None

    async def _context(self, incident: IncidentRef, now: datetime) -> InvestigationContext:
        graph = CallGraph.from_catalog(self._catalog, self._store)
        recent = self._tracker.recent(now, window_s=CHANGE_WINDOW_S)
        assessment = assess(list(incident.anomalies), graph, self._catalog, recent, now=now)
        explanations: dict[int, str] = {}
        for a in incident.anomalies:
            out = await self._repo.anomaly_out(a.id)
            if out is not None:
                explanations[a.id] = out.explanation
        return InvestigationContext(
            incident_id=incident.id,
            assessment=assessment,
            anomalies=incident.anomalies,
            anomaly_explanations=explanations,
            changes=tuple(recent),
            inventory=build_inventory(self._catalog, self._store, recent),
            now=now,
        )

    async def _step(self, incident_id: int, step: TraceStep) -> None:
        try:
            await self._trace.emit(incident_id, step)
        except Exception:
            log.exception("trace emit failed")

    async def _publish(self, incident_id: int) -> None:
        summary = await self._repo.incident_summary(incident_id)
        if summary is not None:
            self._bus.publish("incident.updated", dict(summary.model_dump(mode="json")))
