"""Container log collection: follow each running container's log stream, parse each line into a
`LogRecord` and feed it to the template miner."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final

from sentinel_brain.collectors.docker_api import DockerClient
from sentinel_brain.collectors.docker_stats import parse_docker_time
from sentinel_brain.collectors.model import ContainerSample, LogRecord, LogTemplateHit
from sentinel_brain.collectors.templates import LogTemplateMiner

log = logging.getLogger(__name__)

_LEVELS: Final = {
    "TRACE": "DEBUG",
    "DEBUG": "DEBUG",
    "INFO": "INFO",
    "NOTICE": "INFO",
    "WARN": "WARNING",
    "WARNING": "WARNING",
    "ERR": "ERROR",
    "ERROR": "ERROR",
    "CRITICAL": "CRITICAL",
    "FATAL": "CRITICAL",
    "PANIC": "CRITICAL",
}
_CRITICAL_RE: Final = re.compile(r"\b(?:FATAL|PANIC|CRITICAL)\b", re.IGNORECASE)
_ERROR_RE: Final = re.compile(r"\bERROR\b", re.IGNORECASE)
_WARN_RE: Final = re.compile(r"\bWARN(?:ING)?\b", re.IGNORECASE)
_RESERVED: Final = frozenset({"ts", "level", "msg", "trace_id", "service"})


def _level(raw: object) -> str:
    return _LEVELS.get(str(raw).strip().upper(), "INFO")


def _guess_level(line: str) -> str:
    if _CRITICAL_RE.search(line):
        return "CRITICAL"
    if _ERROR_RE.search(line):
        return "ERROR"
    if _WARN_RE.search(line):
        return "WARNING"
    return "INFO"


def _parse_ts(raw: object, default: datetime) -> datetime:
    nanos = parse_docker_time(raw)
    return datetime.fromtimestamp(nanos / 1e9, UTC) if nanos is not None else default


def parse_log_line(service: str, container: str, line: str, now: datetime) -> LogRecord:
    """One log line -> `LogRecord`. ShopLite writes JSON; shop-db/redis write plain text."""
    text = line.strip()
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
        if isinstance(payload, dict) and "msg" in payload:
            trace = payload.get("trace_id")
            return LogRecord(
                ts=_parse_ts(payload.get("ts"), now),
                service=service,
                container=container,
                level=_level(payload.get("level", "INFO")),
                msg=str(payload["msg"]),
                trace_id=str(trace) if trace else None,
                fields={k: v for k, v in payload.items() if k not in _RESERVED},
            )
    return LogRecord(
        ts=now, service=service, container=container, level=_guess_level(text), msg=text
    )


def split_docker_timestamp(line: str) -> tuple[int | None, str]:
    """`2026-12-05T10:00:00.123456789Z message` -> (unix ns, `message`)."""
    head, sep, rest = line.partition(" ")
    if sep:
        nanos = parse_docker_time(head)
        if nanos is not None:
            return nanos, rest
    return None, line


_IDLE_CLOSE_MARKERS: Final = (
    "peer closed connection without sending complete message body",
    "RemoteProtocolError",
    "Server disconnected",
)


def idle_close(exc: BaseException) -> bool:
    """True when a follow stream was closed by the other side (proxy idle timeout), not broken."""
    text = repr(exc)
    return any(m in text for m in _IDLE_CLOSE_MARKERS)


@dataclass(slots=True)
class _Follower:
    container: ContainerSample
    task: asyncio.Task[None] | None = None
    last_ns: int = 0
    failures: int = 0
    lines: int = 0
    seen: set[str] = field(default_factory=set)


class LogCollector:
    """Keeps one follower task per running container. `on_hit` is a public attribute so the runner
    can bind it after construction."""

    def __init__(
        self,
        docker: DockerClient,
        miner: LogTemplateMiner,
        on_hit: Callable[[LogTemplateHit], None],
        *,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        lookback_s: int = 10,
        max_backoff_s: float = 15.0,
    ) -> None:
        self._docker = docker
        self._miner = miner
        self.on_hit = on_hit
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep
        self._lookback = lookback_s
        self._max_backoff = max_backoff_s
        self._followers: dict[str, _Follower] = {}

    @property
    def followed(self) -> list[str]:
        return sorted(f.container.container for f in self._followers.values())

    @property
    def failing(self) -> int:
        """Followers whose last stream attempt failed."""
        return sum(1 for f in self._followers.values() if f.failures > 0)

    async def sync(self, containers: Iterable[ContainerSample]) -> None:
        running = {c.container_id: c for c in containers if c.running}
        gone = [cid for cid in self._followers if cid not in running]
        await self._cancel(gone)
        for cid, sample in running.items():
            follower = self._followers.get(cid)
            if follower is None:
                follower = self._followers[cid] = _Follower(container=sample)
            follower.container = sample
            if follower.task is None or follower.task.done():
                follower.task = asyncio.create_task(
                    self._follow(follower), name=f"logs:{sample.container}"
                )

    async def stop(self) -> None:
        await self._cancel(list(self._followers))

    async def _cancel(self, ids: list[str]) -> None:
        tasks = []
        for cid in ids:
            follower = self._followers.pop(cid)
            if follower.task is not None and not follower.task.done():
                follower.task.cancel()
                tasks.append(follower.task)
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _follow(self, f: _Follower) -> None:
        since = int(self._clock().timestamp()) - self._lookback
        backoff = 1.0
        while True:
            received = False
            try:
                async for _stream, line in self._docker.logs(
                    f.container.container_id, since, timestamps=True
                ):
                    nanos, text = split_docker_timestamp(line)
                    if nanos is not None:
                        if nanos < f.last_ns or (nanos == f.last_ns and text in f.seen):
                            continue  # overlap after reconnecting with `since`
                        if nanos > f.last_ns:
                            f.last_ns, f.seen = nanos, set()
                        f.seen.add(text)
                    if not received:
                        f.failures = 0  # the stream works again
                    received = True
                    f.lines += 1
                    self._handle(f.container, text, nanos)
                f.failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if idle_close(exc):
                    # The socket proxy drops idle follow streams (a quiet container such as
                    # redis logs nothing for minutes): reconnect, but it is not a failure.
                    f.failures = 0
                    log.info(
                        "log stream of %s closed while idle; reconnecting",
                        f.container.container,
                    )
                else:
                    f.failures += 1
                    log.warning("log stream of %s failed: %r", f.container.container, exc)
            if f.last_ns:
                since = f.last_ns // 1_000_000_000
            if received:
                backoff = 1.0
            await self._sleep(backoff)
            backoff = min(backoff * 2, self._max_backoff)

    def _handle(self, c: ContainerSample, text: str, nanos: int | None) -> None:
        if not text.strip():
            return
        now = datetime.fromtimestamp(nanos / 1e9, UTC) if nanos is not None else self._clock()
        try:
            record = parse_log_line(c.service, c.container, text, now)
            hit = self._miner.add(record)
            self.on_hit(hit)
        except Exception:
            log.exception("log line handling failed for %s", c.container)
