"""In-process pub/sub (BUILD_PLAN 6.3). Publishing never blocks: a slow subscriber loses its oldest
events, never the publisher's time.

Internal event types used so far:
- `telemetry.tick`  data: {}                      after every collector sample is merged (every 5 s)
- `docker.event`    data: DockerEvent fields      container start/stop/die/oom/health_status
- `log.template`    data: LogTemplateHit fields   only for *new* templates or ERROR/CRITICAL lines
- `anomaly.new`     data: API anomaly object      published by the Monitor agent (Phase 3)
- `incident.created` / `incident.updated`   data: API incident summary (Phase 3)
`metrics.tick` WebSocket messages are built from `telemetry.tick` by sentinel_brain/api/ws.py; the
API-shaped events above are forwarded as they are.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class Event:
    type: str
    ts: datetime
    data: Mapping[str, Any] = field(default_factory=dict)


class Subscription:
    def __init__(self, bus: EventBus, maxsize: int, types: frozenset[str] | None) -> None:
        self._bus = bus
        self._types = types
        self.queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=maxsize)
        self.dropped = 0

    def wants(self, event: Event) -> bool:
        return self._types is None or event.type in self._types

    def offer(self, event: Event) -> None:
        if self.queue.full():
            self.queue.get_nowait()
            self.dropped += 1
        self.queue.put_nowait(event)

    async def get(self) -> Event:
        return await self.queue.get()

    def close(self) -> None:
        self._bus.unsubscribe(self)

    async def __aiter__(self) -> AsyncIterator[Event]:
        while True:
            yield await self.queue.get()


class EventBus:
    def __init__(self, clock: Callable[[], datetime] | None = None) -> None:
        self._subs: list[Subscription] = []
        self._clock = clock or (lambda: datetime.now(UTC))

    def subscribe(self, *types: str, maxsize: int = 256) -> Subscription:
        sub = Subscription(self, maxsize, frozenset(types) if types else None)
        self._subs.append(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        if sub in self._subs:
            self._subs.remove(sub)

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)

    def publish(self, type_: str, data: Mapping[str, Any] | None = None) -> Event:
        event = Event(type=type_, ts=self._clock(), data=dict(data or {}))
        for sub in list(self._subs):
            if sub.wants(event):
                sub.offer(event)
        return event
