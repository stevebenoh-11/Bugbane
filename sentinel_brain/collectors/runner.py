"""Collector runner: the 5 s sample loop (Prometheus + Docker -> store -> `telemetry.tick`), the
Docker events loop and the log followers. Each component fails in isolation and reports a status.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections.abc import Callable, Coroutine, Iterable, Sequence
from datetime import UTC, datetime
from typing import Any, Final, Literal, Protocol, TypeVar

import httpx

from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import Catalog
from sentinel_brain.collectors.docker_api import DockerClient
from sentinel_brain.collectors.docker_stats import DockerStatsCollector
from sentinel_brain.collectors.events import DockerEventsCollector
from sentinel_brain.collectors.logs import LogCollector
from sentinel_brain.collectors.model import (
    ContainerSample,
    DockerEvent,
    DockerPoll,
    LogTemplateHit,
    PromPoll,
)
from sentinel_brain.collectors.prometheus import PrometheusCollector
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.collectors.templates import LogTemplateMiner
from sentinel_brain.settings import BrainSettings

log = logging.getLogger(__name__)

ComponentStatus = Literal["ok", "degraded", "down", "unknown"]
DOWN_AFTER_FAILURES: Final = 3
_PUBLISHED_LEVELS: Final = frozenset({"ERROR", "CRITICAL"})
T = TypeVar("T")


# Structural types, so tests (and later phases) can plug in fakes.
class PromSource(Protocol):
    async def poll(self, now: datetime) -> PromPoll: ...


class DockerSource(Protocol):
    async def poll(self, now: datetime) -> DockerPoll: ...


class EventSource(Protocol):
    @property
    def connected(self) -> bool: ...
    @property
    def consecutive_failures(self) -> int: ...
    async def run(self) -> None: ...


class LogSource(Protocol):
    @property
    def failing(self) -> int: ...
    async def sync(self, containers: Iterable[ContainerSample]) -> None: ...
    async def stop(self) -> None: ...


class _Component:
    def __init__(self) -> None:
        self.attempts = 0
        self.failures = 0  # consecutive

    def ok(self) -> None:
        self.attempts += 1
        self.failures = 0

    def fail(self) -> None:
        self.attempts += 1
        self.failures += 1

    @property
    def status(self) -> ComponentStatus:
        if self.attempts == 0:
            return "unknown"
        if self.failures == 0:
            return "ok"
        return "down" if self.failures >= DOWN_AFTER_FAILURES else "degraded"


def event_payload(ev: DockerEvent) -> dict[str, Any]:
    return {
        "ts": ev.ts.isoformat(),
        "service": ev.service,
        "container": ev.container,
        "action": ev.action,
        "exit_code": ev.exit_code,
        "attributes": dict(ev.attributes),
    }


def log_hit_payload(hit: LogTemplateHit) -> dict[str, Any]:
    return {
        "ts": hit.ts.isoformat(),
        "service": hit.service,
        "template_id": hit.template_id,
        "template": hit.template,
        "level": hit.level,
        "is_new": hit.is_new,
        "count": hit.count,
        "example": hit.example,
    }


class CollectorRunner:
    def __init__(
        self,
        settings: BrainSettings,
        catalog: Catalog,
        store: TelemetryStore,
        bus: EventBus,
        prom: PromSource,
        stats: DockerSource,
        events: EventSource,
        logs: LogSource,
        clock: Callable[[], datetime] | None = None,
        *,
        clients: Sequence[httpx.AsyncClient] = (),
        poll_timeout_s: float | None = None,
    ) -> None:
        self._settings = settings
        self._expected = [s.name for s in catalog.app_services()]
        self._store = store
        self._bus = bus
        self._prom = prom
        self._stats = stats
        self._events = events
        self._logs = logs
        self._clock = clock or (lambda: datetime.now(UTC))
        self._clients = tuple(clients)
        self._poll_timeout = poll_timeout_s or max(2.0 * settings.sample_interval_s, 8.0)
        self._prom_state = _Component()
        self._docker_state = _Component()
        self._logs_state = _Component()
        self._events_started = False
        self._tasks: list[asyncio.Task[None]] = []

    # ---------- lifecycle ----------
    async def start(self) -> None:
        if self._tasks:
            return
        self._events_started = True
        self._tasks = [
            asyncio.create_task(self._sample_loop(), name="collectors:sample"),
            asyncio.create_task(self._events_loop(), name="collectors:events"),
        ]

    async def stop(self) -> None:
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        try:
            await self._logs.stop()
        except Exception:
            log.exception("stopping log followers failed")

    async def aclose(self) -> None:
        """Stop everything and close the HTTP clients this runner owns."""
        await self.stop()
        for client in self._clients:
            await client.aclose()

    # ---------- status ----------
    def status(self) -> dict[str, str]:
        """{prometheus, docker, events, logs} -> ok | degraded | down | unknown."""
        return {
            "prometheus": self._prom_state.status,
            "docker": self._docker_state.status,
            "events": self._events_status(),
            "logs": self._logs_status(),
        }

    def _events_status(self) -> ComponentStatus:
        if not self._events_started:
            return "unknown"
        if self._events.connected:
            return "ok"
        failures = self._events.consecutive_failures
        if failures >= DOWN_AFTER_FAILURES:
            return "down"
        return "degraded" if failures else "unknown"

    def _logs_status(self) -> ComponentStatus:
        status = self._logs_state.status
        if status == "ok" and self._logs.failing:
            return "degraded"
        return status

    # ---------- sampling ----------
    async def sample_once(self) -> None:
        ts = self._clock()
        prom, docker = await asyncio.gather(
            self._guarded("prometheus", self._prom.poll(ts), self._prom_state),
            self._guarded("docker", self._stats.poll(ts), self._docker_state),
        )
        if prom is not None:
            self._store.record_prom(prom)
        if docker is not None:
            self._store.record_docker(docker)
        self._store.merge(ts, expected=self._expected)
        self._bus.publish("telemetry.tick", {})
        if docker is not None:
            try:
                await self._logs.sync(docker.containers)
            except Exception as exc:
                self._logs_state.fail()
                log.warning("log follower sync failed: %r", exc)
            else:
                self._logs_state.ok()

    async def _guarded(
        self, name: str, coro: Coroutine[Any, Any, T], state: _Component
    ) -> T | None:
        try:
            async with asyncio.timeout(self._poll_timeout):
                result = await coro
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state.fail()
            log.warning("%s poll failed (%d in a row): %r", name, state.failures, exc)
            return None
        state.ok()
        return result

    async def _sample_loop(self) -> None:
        interval = self._settings.sample_interval_s
        next_at = time.monotonic()
        while True:
            try:
                await self.sample_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("collector sample failed")
            next_at += interval
            now = time.monotonic()
            if next_at < now:  # overran: skip the missed slots instead of bursting
                next_at += math.ceil((now - next_at) / interval) * interval
            await asyncio.sleep(next_at - now)

    async def _events_loop(self) -> None:
        while True:
            try:
                await self._events.run()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("docker events loop crashed; restarting")
            await asyncio.sleep(5.0)

    # ---------- callbacks ----------
    def handle_event(self, ev: DockerEvent) -> None:
        self._store.record_event(ev)
        self._bus.publish("docker.event", event_payload(ev))

    def handle_log_hit(self, hit: LogTemplateHit) -> None:
        self._store.record_log(hit)
        if hit.is_new or hit.level in _PUBLISHED_LEVELS:
            self._bus.publish("log.template", log_hit_payload(hit))


def build_runner(
    settings: BrainSettings, catalog: Catalog, store: TelemetryStore, bus: EventBus
) -> CollectorRunner:
    """Wire the real collectors. Call `await runner.start()` and, on shutdown, `runner.aclose()`."""
    prom_http = httpx.AsyncClient(timeout=httpx.Timeout(4.0), trust_env=False)
    docker_http = httpx.AsyncClient(
        base_url=settings.docker_url,
        timeout=httpx.Timeout(10.0, read=None),  # log/event streams stay open indefinitely
        trust_env=False,
    )
    docker = DockerClient(docker_http)
    events = DockerEventsCollector(docker, _drop_event)
    logs = LogCollector(docker, LogTemplateMiner(), _drop_hit)
    runner = CollectorRunner(
        settings,
        catalog,
        store,
        bus,
        prom=PrometheusCollector(prom_http, settings.prometheus_url, settings.rate_window),
        stats=DockerStatsCollector(docker),
        events=events,
        logs=logs,
        clients=(prom_http, docker_http),
    )
    events.on_event = runner.handle_event
    logs.on_hit = runner.handle_log_hit
    return runner


def _drop_event(_: DockerEvent) -> None:
    return None


def _drop_hit(_: LogTemplateHit) -> None:
    return None
