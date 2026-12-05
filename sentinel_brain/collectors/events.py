"""Docker events collector: container lifecycle events streamed forever, with reconnect."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Final

from sentinel_brain.collectors.docker_api import SERVICE_LABEL, DockerClient, as_obj
from sentinel_brain.collectors.model import DockerEvent

log = logging.getLogger(__name__)

# Lifecycle actions worth recording. Everything else (notably the exec_* events every healthcheck
# produces, attach/resize/top/...) is noise.
_ACTIONS: Final = frozenset(
    {"create", "start", "restart", "stop", "die", "kill", "oom", "pause", "unpause", "destroy"}
)
_KEPT_ATTRIBUTES: Final = frozenset({"name", "image", "exitCode", "signal"})


def map_event(raw: Mapping[str, Any]) -> DockerEvent | None:
    """Docker Engine event JSON -> `DockerEvent`; None for non-container or noise events."""
    if raw.get("Type", "container") != "container":
        return None
    action = str(raw.get("Action") or raw.get("status") or "")
    if action not in _ACTIONS and not action.startswith("health_status"):
        return None
    actor = as_obj(raw.get("Actor"))
    attrs_raw = as_obj(actor.get("Attributes"))
    attrs = {str(k): str(v) for k, v in attrs_raw.items()}
    exit_code: int | None = None
    if "exitCode" in attrs:
        try:
            exit_code = int(attrs["exitCode"])
        except ValueError:
            exit_code = None
    kept = {k: v for k, v in attrs.items() if k in _KEPT_ATTRIBUTES or k.startswith("sentinel.")}
    return DockerEvent(
        ts=_event_time(raw),
        service=attrs.get(SERVICE_LABEL),
        container=attrs.get("name") or str(actor.get("ID") or raw.get("id") or "?")[:12],
        action=action,
        exit_code=exit_code,
        attributes=kept,
    )


def _event_time(raw: Mapping[str, Any]) -> datetime:
    nano = raw.get("timeNano")
    if isinstance(nano, int) and nano > 0:
        return datetime.fromtimestamp(nano / 1e9, UTC)
    secs = raw.get("time")
    if isinstance(secs, int | float) and secs > 0:
        return datetime.fromtimestamp(secs, UTC)
    return datetime.now(UTC)


def _event_key(raw: Mapping[str, Any]) -> tuple[object, ...]:
    actor = as_obj(raw.get("Actor"))
    return (
        raw.get("timeNano") or raw.get("time"),
        actor.get("ID") or raw.get("id"),
        raw.get("Action"),
    )


class DockerEventsCollector:
    """Streams events forever. After a disconnect it reconnects with exponential backoff (1 s ->
    15 s) and `since` = the last event's second, de-duplicating the overlap, so nothing is lost.

    `on_event` is a public attribute so the runner can bind it after construction.
    """

    def __init__(
        self,
        docker: DockerClient,
        on_event: Callable[[DockerEvent], None],
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], datetime] | None = None,
        max_backoff_s: float = 15.0,
    ) -> None:
        self._docker = docker
        self.on_event = on_event
        self._sleep = sleep
        self._clock = clock or (lambda: datetime.now(UTC))
        self._max_backoff = max_backoff_s
        self.connected = False
        self.consecutive_failures = 0
        self._since: int | None = None
        self._recent: deque[tuple[object, ...]] = deque(maxlen=512)

    def _on_connect(self) -> None:
        self.connected = True
        self.consecutive_failures = 0
        if self._since is None:  # first connection: from now on, never lose an event again
            self._since = int(self._clock().timestamp())

    async def run(self) -> None:
        backoff = 1.0
        while True:
            received = False
            try:
                async for raw in self._docker.events(self._since, on_connect=self._on_connect):
                    received = True
                    self._handle(raw)
                log.info("docker event stream ended; reconnecting")
            except asyncio.CancelledError:
                self.connected = False
                raise
            except Exception as exc:
                self.consecutive_failures += 1
                log.warning(
                    "docker event stream failed (%d in a row): %r", self.consecutive_failures, exc
                )
            self.connected = False
            if received:
                backoff = 1.0
            await self._sleep(backoff)
            backoff = min(backoff * 2, self._max_backoff)

    def _handle(self, raw: Mapping[str, Any]) -> None:
        secs = raw.get("time")
        if isinstance(secs, int) and (self._since is None or secs > self._since):
            self._since = secs
        key = _event_key(raw)
        if key in self._recent:  # overlap after a reconnect with `since`
            return
        self._recent.append(key)
        event = map_event(raw)
        if event is None:
            return
        try:
            self.on_event(event)
        except Exception:
            log.exception("docker event handler failed")
