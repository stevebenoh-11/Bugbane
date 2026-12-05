"""Recent changes per service (deploys, version changes, container lifecycle) for the root-cause
heuristic "has a recent deploy (<= 10 min) or container event" (BUILD_PLAN 8.3).

Not thread-safe; fed from the event loop. Memory is bounded to the last `max_events` changes.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from typing import Final

from sentinel_brain.collectors.model import DockerEvent
from sentinel_brain.correlation.model import ChangeEvent, ChangeKind

VERSION_ATTRIBUTE: Final = "sentinel.version"
# D-005: a deploy can carry its own (earlier) deploy time, e.g. S8's 45-minute-old bad deploy.
DEPLOYED_AT_ATTRIBUTE: Final = "sentinel.deployed_at"
_ACTIONS: Final[dict[str, ChangeKind]] = {
    "start": "start",
    "die": "die",
    "oom": "oom",
    "restart": "restart",
}


class ChangeTracker:
    def __init__(self, max_events: int = 200) -> None:
        self._versions: dict[str, str] = {}
        self._events: deque[ChangeEvent] = deque(maxlen=max(1, max_events))

    def version(self, service: str) -> str | None:
        """Last version seen starting (or deployed) for `service`."""
        return self._versions.get(service)

    def observe(self, event: DockerEvent) -> ChangeEvent | None:
        """Docker event -> ChangeEvent (also remembered), or None if it is not a tracked change.

        Only `start` events update the known version: during a rolling replace the old container
        may die after the new one started, and must not make the next restart look like a deploy.
        """
        if not event.service:
            return None
        kind = _ACTIONS.get(event.action)
        if kind is None:
            return None
        service = event.service
        version = event.attributes.get(VERSION_ATTRIBUTE) or None
        if kind == "start":
            previous = self._versions.get(service)
            if version is not None:
                self._versions[service] = version
            if previous is not None and version is not None and version != previous:
                ts = _deployed_at(event) or event.ts
                return self._add(ts, service, "version_change", f"{previous} → {version}")
            detail = f"started {version}" if version else "started"
            return self._add(event.ts, service, "start", detail)
        if kind == "die":
            code = "exit code unknown" if event.exit_code is None else f"exit {event.exit_code}"
            return self._add(event.ts, service, "die", code)
        if kind == "oom":
            return self._add(event.ts, service, "oom", "out of memory")
        return self._add(event.ts, service, "restart", "restarted")

    def seed(self, service: str, version: str | None) -> None:
        """Remember the version a running container already had (e.g. after a brain restart), so
        the next start of a different version is reported as a `version_change`. Never overrides
        a version learned from events."""
        if version and service not in self._versions:
            self._versions[service] = version

    def record_deploy(self, ts: datetime, service: str, version: str) -> ChangeEvent:
        """A deploy/rollback performed by Sentinel (Phase 5). Remembers `version` so the container
        start it causes is reported as a plain `start`, not a second version change."""
        previous = self._versions.get(service)
        self._versions[service] = version
        # "v1 → v1" for a redeploy of the running version (reset, re-applied rollback): the
        # fallback RCA must be able to tell it is not a new version (live INC-0015).
        detail = f"{previous} → {version}" if previous else version
        return self._add(ts, service, "deploy", detail)

    def recent(self, now: datetime, window_s: float = 600.0) -> list[ChangeEvent]:
        """Changes at or after `now - window_s`, oldest first."""
        cutoff = now - timedelta(seconds=window_s)
        return sorted((c for c in self._events if c.ts >= cutoff), key=lambda c: c.ts)

    def _add(self, ts: datetime, service: str, kind: ChangeKind, detail: str) -> ChangeEvent:
        change = ChangeEvent(ts=ts, service=service, kind=kind, detail=detail)
        self._events.append(change)
        return change


def _deployed_at(event: DockerEvent) -> datetime | None:
    """The `sentinel.deployed_at` label when it is a valid UTC time no later than the event
    (a label can only backdate a deploy, never move it into the future)."""
    raw = event.attributes.get(DEPLOYED_AT_ATTRIBUTE) or ""
    try:
        ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if ts.tzinfo is None or ts > event.ts:
        return None
    return ts
