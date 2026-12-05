"""`TraceSink` that stores each agent step and pushes it live (`agent.trace` on bus and WebSocket).

The trace is observability, never control flow: `emit` logs and swallows every error. When the
database write fails the step is still published (with `seq: null`) so the dashboard keeps moving.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Final, Protocol

from sentinel_brain.api.ids import format_id
from sentinel_brain.api.state import iso_z
from sentinel_brain.bus import EventBus
from sentinel_brain.investigation.model import TraceStep

log = logging.getLogger(__name__)

AGENT_TRACE_EVENT: Final = "agent.trace"


class TraceRepo(Protocol):
    async def add_trace(
        self, incident_id: int, step: TraceStep, ts: datetime
    ) -> dict[str, Any]: ...


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _unsaved_item(step: TraceStep, ts: datetime) -> dict[str, Any]:
    return {
        "seq": None,
        "ts": iso_z(ts),
        "agent": step.agent,
        "step": step.step,
        "input_summary": step.input_summary,
        "output_summary": step.output_summary,
        "duration_ms": round(step.duration_ms, 1),
        "model": step.model,
        "tokens_in": step.tokens_in,
        "tokens_out": step.tokens_out,
        "ok": step.ok,
    }


class RepoTraceSink:
    def __init__(
        self,
        repo: TraceRepo,
        bus: EventBus,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._repo = repo
        self._bus = bus
        self._clock = clock

    async def emit(self, incident_id: int, step: TraceStep) -> None:
        try:
            ts = self._clock()
        except Exception:
            log.exception("trace clock failed")
            ts = _utcnow()
        try:
            item = await self._repo.add_trace(incident_id, step, ts)
        except Exception:
            log.exception("could not store trace step %s for INC-%04d", step.step, incident_id)
            item = _unsaved_item(step, ts)
        try:
            self._bus.publish(
                AGENT_TRACE_EVENT, {**item, "incident_id": format_id("INC", incident_id)}
            )
        except Exception:
            log.exception("could not publish trace step %s for INC-%04d", step.step, incident_id)


__all__ = ["AGENT_TRACE_EVENT", "RepoTraceSink", "TraceRepo"]
