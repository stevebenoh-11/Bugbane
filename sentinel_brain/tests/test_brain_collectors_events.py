"""DockerEventsCollector: event mapping and reconnect-with-since."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

from sentinel_brain.collectors.docker_api import DockerError
from sentinel_brain.collectors.events import DockerEventsCollector, map_event
from sentinel_brain.collectors.model import DockerEvent

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
T0_S = int(T0.timestamp())


def raw_event(action: str, t: int, *, exit_code: str | None = None, cid: str = "f" * 64) -> Any:
    attrs = {
        "com.docker.compose.service": "orders",
        "image": "sentinel/orders:v1",
        "name": "sentinel-orders-1",
        "sentinel.managed": "true",
        "sentinel.service": "orders",
        "sentinel.version": "v1",
    }
    if exit_code is not None:
        attrs["exitCode"] = exit_code
    return {
        "status": action,
        "id": cid,
        "from": "sentinel/orders:v1",
        "Type": "container",
        "Action": action,
        "Actor": {"ID": cid, "Attributes": attrs},
        "scope": "local",
        "time": t,
        "timeNano": t * 1_000_000_000 + 123,
    }


def test_map_die_event_with_exit_code() -> None:
    ev = map_event(raw_event("die", T0_S, exit_code="137"))
    assert ev is not None
    assert ev.action == "die"
    assert ev.exit_code == 137
    assert ev.service == "orders"
    assert ev.container == "sentinel-orders-1"
    assert ev.ts.replace(microsecond=0) == T0
    assert ev.attributes["sentinel.version"] == "v1"
    assert "com.docker.compose.service" not in ev.attributes


def test_map_health_status_unhealthy() -> None:
    ev = map_event(raw_event("health_status: unhealthy", T0_S))
    assert ev is not None
    assert ev.action == "health_status: unhealthy"
    assert ev.exit_code is None


def test_map_drops_noise() -> None:
    assert map_event(raw_event("exec_start: /bin/sh -c curl -f localhost", T0_S)) is None
    assert map_event(raw_event("exec_die", T0_S)) is None
    assert map_event({"Type": "network", "Action": "connect"}) is None


class FakeDocker:
    def __init__(self, batches: list[list[dict[str, Any]] | Exception]) -> None:
        self.batches = batches
        self.since_calls: list[int | None] = []
        self.parked = asyncio.Event()

    async def events(
        self, since: int | None = None, on_connect: Callable[[], None] | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        self.since_calls.append(since)
        if not self.batches:
            self.parked.set()
            await asyncio.Event().wait()  # stay "connected" forever
        batch = self.batches.pop(0)
        if isinstance(batch, Exception):
            raise batch
        if on_connect is not None:
            on_connect()
        for item in batch:
            yield item


async def test_reconnects_with_since_and_dedupes_overlap() -> None:
    first = [raw_event("die", T0_S + 5, exit_code="1"), raw_event("start", T0_S + 7)]
    # After reconnecting with since=T0+7 Docker replays the event of that second again.
    second = [raw_event("start", T0_S + 7), raw_event("health_status: unhealthy", T0_S + 9)]
    docker = FakeDocker([first, DockerError("proxy restarted"), second])
    got: list[DockerEvent] = []
    sleeps: list[float] = []

    async def fake_sleep(s: float) -> None:
        sleeps.append(s)

    collector = DockerEventsCollector(
        docker,  # type: ignore[arg-type]
        got.append,
        sleep=fake_sleep,
        clock=lambda: T0,
    )
    task = asyncio.create_task(collector.run())
    await asyncio.wait_for(docker.parked.wait(), 2)
    assert docker.since_calls == [None, T0_S + 7, T0_S + 7, T0_S + 9]
    assert [e.action for e in got] == ["die", "start", "health_status: unhealthy"]
    assert got[0].exit_code == 1
    assert sleeps == [1.0, 2.0, 1.0]  # backoff grows on failure, resets after events arrive
    assert collector.consecutive_failures == 0
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert collector.connected is False


async def test_failures_counted_and_backoff_capped() -> None:
    docker = FakeDocker([DockerError("down")] * 6)
    sleeps: list[float] = []

    async def fake_sleep(s: float) -> None:
        sleeps.append(s)

    collector = DockerEventsCollector(
        docker,  # type: ignore[arg-type]
        lambda ev: None,
        sleep=fake_sleep,
        clock=lambda: T0,
    )
    task = asyncio.create_task(collector.run())
    await asyncio.wait_for(docker.parked.wait(), 2)
    assert sleeps == [1.0, 2.0, 4.0, 8.0, 15.0, 15.0]
    assert collector.consecutive_failures == 6
    assert docker.since_calls == [None] * 7  # never connected: nothing to resume from
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
