"""In-memory telemetry store: the latest raw polls plus a per-service ring buffer of merged
`ServiceSnapshot`s (default 30 min at 5 s = 360 points per service).

Single-threaded by design: everything runs on the brain's event loop, so no locks.
"""

from __future__ import annotations

import math
from collections import Counter, deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sentinel_brain.collectors.model import (
    SIGNALS,
    ContainerSample,
    DockerEvent,
    DockerPoll,
    EdgeSample,
    LogTemplateHit,
    PromPoll,
    ServiceHealth,
    ServiceSnapshot,
    Signal,
)

_HEALTH_RANK: dict[ServiceHealth, int] = {
    "down": 4,
    "unhealthy": 3,
    "starting": 2,
    "healthy": 1,
    "unknown": 0,
}


@dataclass(frozen=True, slots=True)
class Stats:
    mean: float
    std: float
    n: int


class TelemetryStore:
    def __init__(
        self,
        *,
        retention_s: int = 1800,
        step_s: float = 5.0,
        max_events: int = 500,
        max_log_hits: int = 500,
        stale_after_s: float | None = None,
    ) -> None:
        self.retention_s = retention_s
        self.step_s = step_s
        self._maxlen = max(1, math.ceil(retention_s / step_s))
        self._stale = timedelta(seconds=stale_after_s if stale_after_s else step_s * 3)
        self._series: dict[str, deque[ServiceSnapshot]] = {}
        self._prom: PromPoll | None = None
        self._docker: DockerPoll | None = None
        self._events: deque[DockerEvent] = deque(maxlen=max_events)
        self._log_hits: deque[LogTemplateHit] = deque(maxlen=max_log_hits)
        self._templates: dict[tuple[str, int], LogTemplateHit] = {}

    # ---------- writers (collectors) ----------
    def record_prom(self, poll: PromPoll) -> None:
        self._prom = poll

    def record_docker(self, poll: DockerPoll) -> None:
        self._docker = poll

    def record_event(self, event: DockerEvent) -> None:
        self._events.append(event)

    def record_log(self, hit: LogTemplateHit) -> None:
        self._log_hits.append(hit)
        self._templates[(hit.service, hit.template_id)] = hit

    def merge(self, ts: datetime, expected: Iterable[str] = ()) -> dict[str, ServiceSnapshot]:
        """Merge the latest polls into one snapshot per service and append it to the ring buffer.

        `expected` (the catalog's app services) get a snapshot even with no data, so a service whose
        containers are all gone shows up as `down` instead of silently disappearing.
        """
        prom = self._prom if self._prom and ts - self._prom.ts <= self._stale else None
        docker = self._docker if self._docker and ts - self._docker.ts <= self._stale else None
        names = set(expected)
        if prom:
            names.update(prom.services)
        if docker:
            names.update(c.service for c in docker.containers)
        out: dict[str, ServiceSnapshot] = {}
        for name in sorted(names):
            snap = self._snapshot(ts, name, prom, docker)
            buf = self._series.get(name)
            if buf is None:
                buf = self._series[name] = deque(maxlen=self._maxlen)
            buf.append(snap)
            out[name] = snap
        return out

    def _snapshot(
        self, ts: datetime, name: str, prom: PromPoll | None, docker: DockerPoll | None
    ) -> ServiceSnapshot:
        values: dict[Signal, float | None] = dict.fromkeys(SIGNALS)
        p = prom.services.get(name) if prom else None
        if p:
            values["rps"] = p.rps
            values["p95_ms"] = p.p95_ms
            values["error_rate"] = p.error_rate
            values["db_pool_in_use"] = p.db_pool_in_use
        health: ServiceHealth = "unknown"
        replicas = 0
        version: str | None = None
        if docker is not None:
            containers = [c for c in docker.containers if c.service == name]
            running = [c for c in containers if c.running]
            replicas = len(running)
            values["restarts"] = float(sum(c.restarts for c in containers))
            cpu = [c.cpu_pct for c in running if c.cpu_pct is not None]
            mem = [c.mem_mb for c in running if c.mem_mb is not None]
            mem_pct = [c.mem_pct for c in running if c.mem_pct is not None]
            values["cpu_pct"] = sum(cpu) / len(cpu) if cpu else None
            values["mem_mb"] = max(mem) if mem else None
            values["mem_pct"] = max(mem_pct) if mem_pct else None
            health = _roll_up_health(running) if running else "down"
            versions = Counter(c.version for c in running if c.version)
            version = versions.most_common(1)[0][0] if versions else None
        return ServiceSnapshot(
            ts=ts, service=name, values=values, health=health, replicas=replicas, version=version
        )

    # ---------- readers ----------
    def services(self) -> list[str]:
        return sorted(self._series)

    def latest(self, service: str) -> ServiceSnapshot | None:
        buf = self._series.get(service)
        return buf[-1] if buf else None

    def latest_all(self) -> dict[str, ServiceSnapshot]:
        return {name: buf[-1] for name, buf in self._series.items() if buf}

    def snapshots(self, service: str, window_s: float | None = None) -> list[ServiceSnapshot]:
        buf = self._series.get(service)
        if not buf:
            return []
        if window_s is None:
            return list(buf)
        cutoff = buf[-1].ts - timedelta(seconds=window_s)
        return [s for s in buf if s.ts > cutoff]

    def series(
        self, service: str, signal: Signal, window_s: float | None = None
    ) -> list[tuple[datetime, float | None]]:
        return [(s.ts, s.get(signal)) for s in self.snapshots(service, window_s)]

    def baseline(self, service: str, signal: Signal, window_s: float | None = None) -> Stats | None:
        """Mean and population std of the non-null values in the window; None with < 2 values."""
        vals = [v for _, v in self.series(service, signal, window_s) if v is not None]
        if len(vals) < 2:
            return None
        mean = sum(vals) / len(vals)
        var = sum((v - mean) ** 2 for v in vals) / len(vals)
        return Stats(mean=mean, std=math.sqrt(var), n=len(vals))

    def edges(self) -> tuple[EdgeSample, ...]:
        return self._prom.edges if self._prom else ()

    def containers(self, service: str | None = None) -> list[ContainerSample]:
        if self._docker is None:
            return []
        return [c for c in self._docker.containers if service is None or c.service == service]

    def events(self, limit: int = 100, service: str | None = None) -> list[DockerEvent]:
        items = [e for e in self._events if service is None or e.service == service]
        return items[-limit:]

    def log_hits(self, limit: int = 100, service: str | None = None) -> list[LogTemplateHit]:
        items = [h for h in self._log_hits if service is None or h.service == service]
        return items[-limit:]

    def templates(self, service: str) -> list[LogTemplateHit]:
        return [h for (svc, _), h in self._templates.items() if svc == service]

    @property
    def last_prom_ts(self) -> datetime | None:
        return self._prom.ts if self._prom else None

    @property
    def last_docker_ts(self) -> datetime | None:
        return self._docker.ts if self._docker else None


def _roll_up_health(running: list[ContainerSample]) -> ServiceHealth:
    worst: ServiceHealth = "healthy"
    for c in running:
        h: ServiceHealth = "healthy" if c.health == "none" else c.health
        if _HEALTH_RANK[h] > _HEALTH_RANK[worst]:
            worst = h
    return worst
