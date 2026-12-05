"""Docker collector: container state, health and resource usage -> `DockerPoll`."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Final

from sentinel_brain.collectors.docker_api import SERVICE_LABEL, DockerClient, DockerError, as_obj
from sentinel_brain.collectors.model import ContainerHealth, ContainerSample, DockerPoll

log = logging.getLogger(__name__)

_MIB: Final = 1024 * 1024
_HEALTH: Final[Mapping[str, ContainerHealth]] = {
    "healthy": "healthy",
    "unhealthy": "unhealthy",
    "starting": "starting",
}


def parse_docker_time(raw: object) -> int | None:
    """RFC 3339 (nanosecond) timestamp -> unix nanoseconds. None for missing/zero times."""
    if not isinstance(raw, str) or not raw or raw.startswith("0001-01-01"):
        return None
    text = raw.strip()
    tz = ""
    if text.endswith("Z"):
        text, tz = text[:-1], "+00:00"
    elif len(text) > 6 and text[-6] in "+-" and text[-3] == ":":
        text, tz = text[:-6], text[-6:]
    frac = "0"
    if "." in text:
        text, frac = text.split(".", 1)
    try:
        base = datetime.fromisoformat(text + (tz or "+00:00"))
        nanos = int(frac[:9].ljust(9, "0"))
    except ValueError:
        return None
    return int(base.timestamp()) * 1_000_000_000 + nanos


def _health(state: Mapping[str, Any]) -> ContainerHealth:
    if not state.get("Running"):
        return "down"
    health = state.get("Health")
    if not isinstance(health, dict):
        return "none"
    return _HEALTH.get(str(health.get("Status", "")), "none")


def _health_from_status_text(running: bool, status: str) -> ContainerHealth:
    """Fallback from the list endpoint's `Status`, e.g. `Up 3 minutes (healthy)`."""
    if not running:
        return "down"
    if "(unhealthy)" in status:
        return "unhealthy"
    if "(healthy)" in status:
        return "healthy"
    if "health: starting" in status:
        return "starting"
    return "none"


def _memory(stats: Mapping[str, Any]) -> tuple[float | None, float | None]:
    mem = stats.get("memory_stats")
    if not isinstance(mem, dict):
        return None, None
    usage = mem.get("usage")
    if not isinstance(usage, int | float):
        return None, None
    inner = as_obj(mem.get("stats"))
    # Like `docker stats`: page cache that can be reclaimed is not "used" memory.
    inactive = inner.get("inactive_file", inner.get("total_inactive_file", 0))
    used = float(usage)
    if isinstance(inactive, int | float) and 0 <= inactive <= usage:
        used -= float(inactive)
    limit = mem.get("limit")
    pct = used / float(limit) * 100.0 if isinstance(limit, int | float) and limit > 0 else None
    return used / _MIB, pct


class DockerStatsCollector:
    def __init__(
        self, docker: DockerClient, *, monotonic_ns: Callable[[], int] = time.monotonic_ns
    ) -> None:
        self._docker = docker
        self._monotonic_ns = monotonic_ns
        # container id -> (cpu total_usage ns, sample time ns) of the previous poll
        self._prev_cpu: dict[str, tuple[int, int]] = {}
        self._last_restarts: dict[str, int] = {}

    async def poll(self, now: datetime) -> DockerPoll:
        listed = await self._docker.list_containers()  # failure here fails the poll
        results = await asyncio.gather(
            *(self._one(entry) for entry in listed), return_exceptions=True
        )
        samples: list[ContainerSample] = []
        for entry, result in zip(listed, results, strict=True):
            if isinstance(result, BaseException):
                log.warning("docker sample of %s failed: %r", entry.get("Id", "?"), result)
            elif result is not None:
                samples.append(result)
        seen = {s.container_id for s in samples}
        for cid in list(self._prev_cpu):
            if cid not in seen:
                del self._prev_cpu[cid]
        for cid in list(self._last_restarts):
            if cid not in seen:
                del self._last_restarts[cid]
        samples.sort(key=lambda s: (s.service, s.container))
        return DockerPoll(ts=now, containers=tuple(samples))

    async def _one(self, entry: Mapping[str, Any]) -> ContainerSample | None:
        cid = str(entry.get("Id", ""))
        if not cid:
            return None
        listed_running = entry.get("State") == "running"
        inspect_res, stats_res = await asyncio.gather(
            self._docker.inspect(cid),
            self._docker.stats(cid) if listed_running else _none(),
            return_exceptions=True,
        )
        stats: Mapping[str, Any] | None = None
        if isinstance(stats_res, BaseException):
            log.warning("docker stats of %s failed: %r", cid[:12], stats_res)
        else:
            stats = stats_res
        if isinstance(inspect_res, BaseException):
            log.warning("docker inspect of %s failed, using list data: %r", cid[:12], inspect_res)
            sample = self._from_list(entry)
        else:
            sample = self._from_inspect(cid, inspect_res)
        if sample is None:
            return None
        self._last_restarts[cid] = sample.restarts
        if not sample.running or stats is None:
            self._prev_cpu.pop(cid, None)
            return sample
        cpu = self._cpu_pct(cid, stats)
        mem_mb, mem_pct = _memory(stats)
        return ContainerSample(
            service=sample.service,
            container=sample.container,
            container_id=sample.container_id,
            version=sample.version,
            running=sample.running,
            health=sample.health,
            restarts=sample.restarts,
            cpu_pct=cpu,
            mem_mb=mem_mb,
            mem_pct=mem_pct,
            exit_code=sample.exit_code,
            oom_killed=sample.oom_killed,
        )

    def _from_inspect(self, cid: str, info: Mapping[str, Any]) -> ContainerSample | None:
        config = as_obj(info.get("Config"))
        labels = config.get("Labels") or {}
        service = labels.get(SERVICE_LABEL) if isinstance(labels, dict) else None
        if not service:
            return None
        state = as_obj(info.get("State"))
        running = bool(state.get("Running"))
        exit_code = state.get("ExitCode")
        return ContainerSample(
            service=str(service),
            container=str(info.get("Name", cid[:12])).lstrip("/"),
            container_id=cid,
            version=labels.get("sentinel.version"),
            running=running,
            health=_health(state),
            restarts=int(info.get("RestartCount") or 0),
            cpu_pct=None,
            mem_mb=None,
            mem_pct=None,
            exit_code=None if running or not isinstance(exit_code, int) else exit_code,
            oom_killed=bool(state.get("OOMKilled")),
        )

    def _from_list(self, entry: Mapping[str, Any]) -> ContainerSample | None:
        labels = entry.get("Labels") or {}
        service = labels.get(SERVICE_LABEL) if isinstance(labels, dict) else None
        if not service:
            return None
        cid = str(entry["Id"])
        names = entry.get("Names") or []
        name = str(names[0]).lstrip("/") if names else cid[:12]
        running = entry.get("State") == "running"
        return ContainerSample(
            service=str(service),
            container=name,
            container_id=cid,
            version=labels.get("sentinel.version"),
            running=running,
            health=_health_from_status_text(running, str(entry.get("Status", ""))),
            restarts=self._last_restarts.get(cid, 0),
            cpu_pct=None,
            mem_mb=None,
            mem_pct=None,
        )

    def _cpu_pct(self, cid: str, stats: Mapping[str, Any]) -> float | None:
        cpu_stats = stats.get("cpu_stats")
        usage = cpu_stats.get("cpu_usage") if isinstance(cpu_stats, dict) else None
        total = usage.get("total_usage") if isinstance(usage, dict) else None
        if not isinstance(total, int):
            self._prev_cpu.pop(cid, None)
            return None
        read_ns = parse_docker_time(stats.get("read")) or self._monotonic_ns()
        prev = self._prev_cpu.get(cid)
        self._prev_cpu[cid] = (total, read_ns)
        if prev is None:
            return None
        d_cpu, d_wall = total - prev[0], read_ns - prev[1]
        if d_cpu < 0 or d_wall <= 0:  # counter reset (container restarted) or clock oddity
            return None
        return d_cpu / d_wall * 100.0


async def _none() -> None:
    return None


__all__ = ["DockerError", "DockerStatsCollector", "parse_docker_time"]
