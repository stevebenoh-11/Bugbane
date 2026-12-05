"""DockerClient (read-only, frame parser) and DockerStatsCollector vs mocked Engine API JSON."""

from __future__ import annotations

import json
import struct
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from sentinel_brain.collectors.docker_api import DockerClient, DockerError, FrameParser
from sentinel_brain.collectors.docker_stats import DockerStatsCollector, parse_docker_time

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
MIB = 1024 * 1024


def frame(stream: int, payload: bytes) -> bytes:
    return struct.pack(">BxxxI", stream, len(payload)) + payload


# ---------- realistic Engine API v1.4x fixtures ----------
def list_entry(cid: str, name: str, service: str, *, state: str = "running", **extra: Any) -> Any:
    labels = {"sentinel.service": service, "com.docker.compose.project": "sentinel"}
    if service not in {"shop-db", "redis"}:
        labels |= {"sentinel.version": "v1", "sentinel.managed": "true"}
    return {
        "Id": cid,
        "Names": [f"/{name}"],
        "Image": f"sentinel/{service}:v1",
        "Labels": labels,
        "State": state,
        "Status": "Up 5 minutes (healthy)" if state == "running" else "Exited (137) 1 second ago",
    } | extra


def inspect_doc(
    cid: str,
    name: str,
    service: str,
    *,
    running: bool = True,
    health: str | None = "healthy",
    exit_code: int = 0,
    oom: bool = False,
    restarts: int = 0,
) -> dict[str, Any]:
    state: dict[str, Any] = {
        "Status": "running" if running else "exited",
        "Running": running,
        "Paused": False,
        "Restarting": False,
        "OOMKilled": oom,
        "Dead": False,
        "Pid": 4242 if running else 0,
        "ExitCode": exit_code,
        "Error": "",
        "StartedAt": "2026-12-05T09:55:00.123456789Z",
        "FinishedAt": "0001-01-01T00:00:00Z",
    }
    if health is not None:
        state["Health"] = {"Status": health, "FailingStreak": 0, "Log": []}
    labels = {"sentinel.service": service}
    if service not in {"shop-db", "redis"}:
        labels |= {"sentinel.version": "v1", "sentinel.managed": "true"}
    return {
        "Id": cid,
        "Created": "2026-12-05T09:54:59.000000000Z",
        "Name": f"/{name}",
        "RestartCount": restarts,
        "State": state,
        "Config": {"Hostname": cid[:12], "Labels": labels, "Tty": False},
        "HostConfig": {"Memory": 256 * MIB},
    }


def stats_doc(cid: str, name: str, *, total_ns: int, read: str, usage: int) -> dict[str, Any]:
    return {
        "read": read,
        "preread": "0001-01-01T00:00:00Z",
        "name": f"/{name}",
        "id": cid,
        "pids_stats": {"current": 9, "limit": 4096},
        "cpu_stats": {
            "cpu_usage": {
                "total_usage": total_ns,
                "usage_in_kernelmode": 1,
                "usage_in_usermode": 2,
            },
            "system_cpu_usage": 9_000_000_000_000,
            "online_cpus": 8,
            "throttling_data": {"periods": 0, "throttled_periods": 0, "throttled_time": 0},
        },
        "precpu_stats": {"cpu_usage": {"total_usage": 0}, "throttling_data": {}},
        "memory_stats": {
            "usage": usage,
            "stats": {"inactive_file": 16 * MIB, "active_file": 1, "anon": usage - 16 * MIB},
            "limit": 256 * MIB,
        },
    }


class ChunkStream(httpx.AsyncByteStream):
    """A streamed body delivered in the given chunks (like a chunked Docker response)."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk


class FakeEngine:
    """MockTransport handler emulating the socket proxy; records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.containers: list[dict[str, Any]] = []
        self.inspects: dict[str, dict[str, Any] | int] = {}
        self.stats: dict[str, dict[str, Any] | int] = {}
        self.streams: dict[str, list[bytes]] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/containers/json":
            return httpx.Response(200, json=self.containers)
        if path.endswith("/json"):
            return self._reply(self.inspects.get(path.split("/")[2], 404))
        if path.endswith("/stats"):
            return self._reply(self.stats.get(path.split("/")[2], 404))
        if path in self.streams:
            return httpx.Response(200, stream=ChunkStream(self.streams[path]))
        return httpx.Response(404, json={"message": "page not found"})

    @staticmethod
    def _reply(doc: dict[str, Any] | int) -> httpx.Response:
        if isinstance(doc, int):
            return httpx.Response(doc, json={"message": "No such container"})
        return httpx.Response(200, json=doc)


def make_client(engine: Callable[[httpx.Request], httpx.Response]) -> DockerClient:
    http = httpx.AsyncClient(base_url="http://proxy:2375", transport=httpx.MockTransport(engine))
    return DockerClient(http)


# ---------- frame parser ----------
def test_frame_parser_multiple_frames_per_chunk_and_stderr() -> None:
    p = FrameParser()
    chunk = frame(1, b"line one\n") + frame(2, b"oops\n") + frame(1, b"line two\n")
    assert p.feed(chunk) == [("stdout", "line one"), ("stderr", "oops"), ("stdout", "line two")]


def test_frame_parser_frames_split_across_chunks() -> None:
    data = frame(1, b'{"msg": "hello"}\n') + frame(2, "café ☕\n".encode())
    p = FrameParser()
    out: list[tuple[str, str]] = []
    for i in range(len(data)):  # worst case: one byte per chunk (splits headers and UTF-8)
        out += p.feed(data[i : i + 1])
    assert out == [("stdout", '{"msg": "hello"}'), ("stderr", "café ☕")]


def test_frame_parser_line_spanning_frames_and_flush() -> None:
    p = FrameParser()
    assert p.feed(frame(1, b"part-a ")) == []
    assert p.feed(frame(1, b"part-b\r\ntail")) == [("stdout", "part-a part-b")]
    assert p.flush() == [("stdout", "tail")]


def test_frame_parser_raw_tty_stream() -> None:
    p = FrameParser()
    assert p.feed(b"plain tty line\nsecond") == [("stdout", "plain tty line")]
    assert p.flush() == [("stdout", "second")]


def test_frame_parser_caps_runaway_lines() -> None:
    p = FrameParser(max_line=10)
    out = p.feed(frame(1, b"x" * 25))
    assert out == [("stdout", "x" * 10), ("stdout", "x" * 10)]


def test_parse_docker_time() -> None:
    assert parse_docker_time("2026-12-05T10:00:00.123456789Z") == (
        int(T0.timestamp()) * 1_000_000_000 + 123_456_789
    )
    assert parse_docker_time("2026-12-05T12:00:00.5+02:00") == (
        int(T0.timestamp()) * 1_000_000_000 + 500_000_000
    )
    assert parse_docker_time("0001-01-01T00:00:00Z") is None
    assert parse_docker_time("garbage") is None


# ---------- client ----------
async def test_client_only_sends_get_requests() -> None:
    engine = FakeEngine()
    cid = "a" * 64
    engine.containers = [list_entry(cid, "sentinel-orders-1", "orders")]
    engine.inspects[cid] = inspect_doc(cid, "sentinel-orders-1", "orders")
    engine.stats[cid] = stats_doc(
        cid, "sentinel-orders-1", total_ns=1, read="2026-12-05T10:00:00Z", usage=80 * MIB
    )
    engine.streams[f"/containers/{cid}/logs"] = [frame(1, b"hi\n")]
    engine.streams["/events"] = [b'{"Type":"container","Action":"start"}\n']
    docker = make_client(engine)

    listed = await docker.list_containers()
    await docker.inspect(cid)
    await docker.stats(cid)
    lines = [item async for item in docker.logs(cid, since=123)]
    events = [ev async for ev in docker.events(since=456)]

    assert listed[0]["Id"] == cid
    assert lines == [("stdout", "hi")]
    assert events == [{"Type": "container", "Action": "start"}]
    assert engine.requests and {r.method for r in engine.requests} == {"GET"}
    list_req, _, stats_req, logs_req, events_req = engine.requests
    assert list_req.url.params["all"] == "1"
    assert json.loads(list_req.url.params["filters"]) == {"label": ["sentinel.service"]}
    assert stats_req.url.params["stream"] == "false"
    assert stats_req.url.params["one-shot"] == "true"
    assert logs_req.url.params["follow"] == "1"
    assert logs_req.url.params["stdout"] == logs_req.url.params["stderr"] == "1"
    assert logs_req.url.params["since"] == "123"
    assert events_req.url.params["since"] == "456"
    assert json.loads(events_req.url.params["filters"]) == {
        "label": ["sentinel.service"],
        "type": ["container"],
    }


async def test_client_rejects_bad_ids_and_errors() -> None:
    engine = FakeEngine()
    docker = make_client(engine)
    with pytest.raises(DockerError):
        await docker.inspect("../../info")
    with pytest.raises(DockerError):
        await docker.inspect("deadbeef")  # 404
    assert all(r.method == "GET" for r in engine.requests)


# ---------- stats collector ----------
def _engine_with(*specs: tuple[str, str, str, dict[str, Any]]) -> FakeEngine:
    engine = FakeEngine()
    for cid, name, service, kw in specs:
        running = kw.get("running", True)
        engine.containers.append(
            list_entry(cid, name, service, state="running" if running else "exited")
        )
        engine.inspects[cid] = inspect_doc(cid, name, service, **kw)
        engine.stats[cid] = stats_doc(
            cid, name, total_ns=10_000_000_000, read="2026-12-05T10:00:00Z", usage=96 * MIB
        )
    return engine


async def test_cpu_pct_from_two_consecutive_stats() -> None:
    cid = "c" * 64
    engine = _engine_with((cid, "sentinel-payments-1", "payments", {}))
    collector = DockerStatsCollector(make_client(engine))

    first = await collector.poll(T0)
    (c,) = first.containers
    assert c.cpu_pct is None  # needs two samples
    assert c.mem_mb == pytest.approx(80.0)  # 96 MiB usage - 16 MiB inactive_file
    assert c.mem_pct == pytest.approx(80 / 256 * 100)

    # 5 s later the container used 2.5 s of CPU -> 50 % of one core
    engine.stats[cid] = stats_doc(
        cid,
        "sentinel-payments-1",
        total_ns=12_500_000_000,
        read="2026-12-05T10:00:05Z",
        usage=96 * MIB,
    )
    (c2,) = (await collector.poll(T0)).containers
    assert c2.cpu_pct == pytest.approx(50.0)
    assert c2.service == "payments"
    assert c2.container == "sentinel-payments-1"
    assert c2.version == "v1"


async def test_health_mapping_oom_and_exit_code() -> None:
    engine = _engine_with(
        ("1" * 64, "sentinel-gateway-1", "gateway", {"health": "healthy", "restarts": 2}),
        ("2" * 64, "sentinel-orders-1", "orders", {"health": "unhealthy"}),
        ("3" * 64, "sentinel-inventory-1", "inventory", {"health": "starting"}),
        ("4" * 64, "sentinel-redis-1", "redis", {"health": None}),
        (
            "5" * 64,
            "sentinel-payments-1",
            "payments",
            {"running": False, "exit_code": 137, "oom": True},
        ),
    )
    poll = await DockerStatsCollector(make_client(engine)).poll(T0)
    by = {c.service: c for c in poll.containers}
    assert by["gateway"].health == "healthy"
    assert by["gateway"].restarts == 2
    assert by["orders"].health == "unhealthy"
    assert by["inventory"].health == "starting"
    assert by["redis"].health == "none"
    assert by["redis"].version is None
    pay = by["payments"]
    assert pay.health == "down"
    assert pay.running is False
    assert pay.exit_code == 137
    assert pay.oom_killed is True
    assert pay.cpu_pct is None and pay.mem_mb is None
    assert by["gateway"].exit_code is None
    # stats are only requested for running containers
    stats_paths = [r.url.path for r in engine.requests if r.url.path.endswith("/stats")]
    assert f"/containers/{'5' * 64}/stats" not in stats_paths
    assert len(stats_paths) == 4


async def test_one_failing_container_does_not_break_the_poll() -> None:
    engine = _engine_with(
        ("1" * 64, "sentinel-gateway-1", "gateway", {}),
        ("2" * 64, "sentinel-orders-1", "orders", {}),
        ("3" * 64, "sentinel-inventory-1", "inventory", {}),
    )
    engine.inspects["2" * 64] = 500  # inspect fails -> fall back to the list entry
    engine.stats["3" * 64] = 500  # stats fail -> no cpu/mem, rest intact
    poll = await DockerStatsCollector(make_client(engine)).poll(T0)
    by = {c.service: c for c in poll.containers}
    assert set(by) == {"gateway", "orders", "inventory"}
    assert by["orders"].running is True
    assert by["orders"].health == "healthy"  # parsed from "Up 5 minutes (healthy)"
    assert by["inventory"].mem_mb is None
    assert by["inventory"].health == "healthy"
    assert by["gateway"].mem_mb == pytest.approx(80.0)


async def test_list_failure_fails_the_poll() -> None:
    def engine(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="proxy down")

    with pytest.raises(DockerError):
        await DockerStatsCollector(make_client(engine)).poll(T0)
