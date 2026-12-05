"""Docker event anomalies.

* `die` with exit code != 0 -> critical, signal "container"; `oom` -> critical; `die` with exit
  code 0 (or unknown) -> warning; a `die` right after a `kill` of the same container (docker stop /
  restart, e.g. a remediation) -> info.
* `health_status: unhealthy` -> warning, signal "health".

An event anomaly is abnormal from its event until `hold_s` after the LAST event of the same
(service, signal); recurring events extend the hold and are counted. Only events newer than the last
processed timestamp are read, so an event that stays in the store's buffer is never counted twice.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from sentinel_brain.collectors.model import DockerEvent
from sentinel_brain.detection.base import Finding
from sentinel_brain.detection.config import EventConfig
from sentinel_brain.detection.model import SEVERITY_RANK, AnomalyCandidate, Severity

_EventId = tuple[datetime, str, str, int | None]


@dataclass(slots=True)
class _Hold:
    candidate: AnomalyCandidate
    first_ts: datetime
    last_ts: datetime
    count: int


class EventDetector:
    def __init__(self, cfg: EventConfig) -> None:
        self._cfg = cfg
        self._last_ts: datetime | None = None
        self._seen_at_last: set[_EventId] = set()
        self._kills: dict[str, datetime] = {}  # container -> last kill
        self._holds: dict[tuple[str, str], _Hold] = {}

    def check(self, ts: datetime, events: Sequence[DockerEvent]) -> list[Finding]:
        for ev in self._fresh(events):
            self._apply(ev)
        out: list[Finding] = []
        for key in sorted(self._holds):
            hold = self._holds[key]
            if (ts - hold.last_ts).total_seconds() >= self._cfg.hold_s:
                del self._holds[key]
                continue
            details = {**hold.candidate.details, "count": hold.count}
            candidate = replace(hold.candidate, details=details)
            out.append(Finding(candidate, persistence=1, close_after=1, started_at=hold.first_ts))
        return out

    def _fresh(self, events: Sequence[DockerEvent]) -> list[DockerEvent]:
        out: list[DockerEvent] = []
        for ev in sorted(events, key=lambda e: e.ts):
            ident: _EventId = (ev.ts, ev.container, ev.action, ev.exit_code)
            if self._last_ts is not None:
                if ev.ts < self._last_ts:
                    continue
                if ev.ts == self._last_ts and ident in self._seen_at_last:
                    continue
            if self._last_ts is None or ev.ts > self._last_ts:
                self._last_ts = ev.ts
                self._seen_at_last = set()
            self._seen_at_last.add(ident)
            out.append(ev)
        return out

    def _apply(self, ev: DockerEvent) -> None:
        if ev.service is None:
            return
        if ev.action == "kill":
            self._kills[ev.container] = ev.ts
            return
        verdict = self._classify(ev)
        if verdict is None:
            return
        signal, severity, score, explanation = verdict
        candidate = AnomalyCandidate(
            service=ev.service,
            signal=signal,
            detector="event",
            kind="observed",
            ts=ev.ts,
            value=float(ev.exit_code) if ev.exit_code is not None else 1.0,
            severity=severity,
            score=score,
            explanation=explanation,
            details={
                "action": ev.action,
                "container": ev.container,
                "exit_code": ev.exit_code,
                "event_ts": ev.ts.isoformat(),
            },
        )
        key = (ev.service, signal)
        hold = self._holds.get(key)
        if hold is None or (ev.ts - hold.last_ts).total_seconds() >= self._cfg.hold_s:
            self._holds[key] = _Hold(candidate, first_ts=ev.ts, last_ts=ev.ts, count=1)
            return
        hold.count += 1
        hold.last_ts = max(hold.last_ts, ev.ts)
        if SEVERITY_RANK[severity] >= SEVERITY_RANK[hold.candidate.severity]:
            hold.candidate = candidate

    def _classify(self, ev: DockerEvent) -> tuple[str, Severity, float, str] | None:
        svc, ctr, code = ev.service, ev.container, ev.exit_code
        if ev.action == "oom":
            return "container", "critical", 0.9, f"{svc} container {ctr} was OOM-killed."
        if ev.action == "die":
            kill = self._kills.get(ctr)
            if kill is not None and 0 <= (ev.ts - kill).total_seconds() <= (
                self._cfg.orderly_stop_window_s
            ):
                return (
                    "container",
                    "info",
                    0.2,
                    (f"{svc} container {ctr} stopped on request (exit code {code})."),
                )
            if code is not None and code != 0:
                return (
                    "container",
                    "critical",
                    0.9,
                    (f"{svc} container {ctr} died with exit code {code}."),
                )
            shown = "unknown" if code is None else str(code)
            return (
                "container",
                "warning",
                0.5,
                (f"{svc} container {ctr} exited (exit code {shown})."),
            )
        if ev.action.startswith("health_status") and "unhealthy" in ev.action:
            return (
                "health",
                "warning",
                0.6,
                (f"{svc} container {ctr} reported unhealthy (Docker healthcheck failing)."),
            )
        return None
