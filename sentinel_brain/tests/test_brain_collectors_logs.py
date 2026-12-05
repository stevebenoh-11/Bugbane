"""Log parsing, Drain3 template mining and the per-container log followers."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from sentinel_brain.collectors.docker_api import DockerError
from sentinel_brain.collectors.logs import LogCollector, parse_log_line, split_docker_timestamp
from sentinel_brain.collectors.model import ContainerSample, LogRecord, LogTemplateHit
from sentinel_brain.collectors.templates import LogTemplateMiner

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)


def rec(msg: str, service: str = "orders", level: str = "WARNING") -> LogRecord:
    return LogRecord(
        ts=T0, service=service, container=f"sentinel-{service}-1", level=level, msg=msg
    )


# ---------- parse_log_line ----------
def test_parse_shoplite_json_line() -> None:
    line = json.dumps(
        {
            "ts": "2026-12-05T10:00:01.250Z",
            "level": "ERROR",
            "service": "orders",
            "version": "v2",
            "msg": "payment failed",
            "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
            "route": "/orders",
            "method": "POST",
            "status": 502,
            "latency_ms": 2003.4,
            "target": "payments",
        }
    )
    r = parse_log_line("orders", "sentinel-orders-1", line, T0)
    assert r.level == "ERROR"
    assert r.msg == "payment failed"
    assert r.trace_id == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert r.ts == datetime(2026, 12, 5, 10, 0, 1, 250000, tzinfo=UTC)
    assert r.service == "orders" and r.container == "sentinel-orders-1"
    assert r.fields["status"] == 502
    assert r.fields["target"] == "payments"
    assert r.fields["version"] == "v2"
    assert "msg" not in r.fields and "level" not in r.fields


def test_parse_warn_maps_to_warning() -> None:
    line = '{"ts": "bad", "level": "warn", "service": "orders", "msg": "slow"}'
    r = parse_log_line("orders", "c", line, T0)
    assert r.level == "WARNING"
    assert r.ts == T0  # unparseable ts -> now
    assert r.trace_id is None


def test_parse_plain_text_lines() -> None:
    pg = parse_log_line(
        "shop-db", "sentinel-shop-db-1", "FATAL:  sorry, too many clients already", T0
    )
    assert pg.level == "CRITICAL"
    assert pg.msg == "FATAL:  sorry, too many clients already"
    assert pg.ts == T0
    assert parse_log_line("shop-db", "c", "ERROR:  relation does not exist", T0).level == "ERROR"
    assert parse_log_line("redis", "c", "1:M # WARNING overcommit_memory", T0).level == "WARNING"
    assert parse_log_line("redis", "c", "1:M * Ready to accept connections", T0).level == "INFO"
    assert parse_log_line("redis", "c", "{not json", T0).level == "INFO"


def test_split_docker_timestamp() -> None:
    nanos, text = split_docker_timestamp('2026-12-05T10:00:00.000000123Z {"msg": "x y"}')
    assert nanos == int(T0.timestamp()) * 1_000_000_000 + 123
    assert text == '{"msg": "x y"}'
    assert split_docker_timestamp("no timestamp here") == (None, "no timestamp here")


# ---------- templates ----------
def test_same_template_for_different_durations() -> None:
    miner = LogTemplateMiner()
    a = miner.add(rec("timeout calling inventory /reserve after 2003 ms"))
    b = miner.add(rec("timeout calling inventory /reserve after 1871 ms"))
    assert a.template_id == b.template_id
    assert a.is_new is True and a.count == 1
    assert b.is_new is False and b.count == 2
    assert "2003" not in b.template and "1871" not in b.template
    assert b.example == "timeout calling inventory /reserve after 1871 ms"
    assert b.level == "WARNING" and b.service == "orders" and b.ts == T0

    c = miner.add(rec("payment declined for order", level="INFO"))
    assert c.template_id != a.template_id
    assert c.is_new is True and c.count == 1


def test_masks_ids_ips_and_numbers() -> None:
    miner = LogTemplateMiner()
    a = miner.add(rec("trace 4bf92f3577b34da6a3ce929d0e0e4736 from 10.0.0.12:5432 took 0.5s"))
    b = miner.add(rec("trace 00f067aa0ba902b7aaaa000011112222 from 172.18.0.7:5432 took 12s"))
    assert a.template_id == b.template_id
    assert "<HEX>" in a.template and "<IP>" in a.template and "<DURATION>" in a.template
    u1 = miner.add(rec("order 3f2504e0-4f89-11d3-9a0c-0305e82c3301 reserved qty 3"))
    u2 = miner.add(rec("order 9b2d1c4e-1234-4abc-8def-0123456789ab reserved qty 12"))
    assert u1.template_id == u2.template_id
    assert "<UUID>" in u2.template and "<NUM>" in u2.template


def test_templates_are_per_service() -> None:
    miner = LogTemplateMiner()
    a = miner.add(rec("db query failed after 30 ms", service="orders"))
    b = miner.add(rec("db query failed after 31 ms", service="payments"))
    assert a.is_new and b.is_new
    assert b.count == 1
    assert miner.template_count("orders") == 1 and miner.template_count("payments") == 1


def test_long_messages_truncated() -> None:
    miner = LogTemplateMiner()
    hit = miner.add(rec("boom " + "x" * 5000))
    assert len(hit.example) == 500
    assert len(hit.template) <= 2000


# ---------- follower lifecycle ----------
def container(cid: str, *, running: bool = True) -> ContainerSample:
    return ContainerSample(
        service="orders",
        container=f"sentinel-orders-{cid}",
        container_id=cid,
        version="v1",
        running=running,
        health="healthy" if running else "down",
        restarts=0,
        cpu_pct=None,
        mem_mb=None,
        mem_pct=None,
    )


class FakeDocker:
    def __init__(self, scripts: dict[str, list[list[str] | Exception]]) -> None:
        self.scripts = scripts
        self.calls: list[tuple[str, int]] = []
        self.parked: dict[str, asyncio.Event] = {cid: asyncio.Event() for cid in scripts}

    async def logs(
        self, container_id: str, since: int, *, timestamps: bool = False
    ) -> AsyncIterator[tuple[str, str]]:
        assert timestamps
        self.calls.append((container_id, since))
        script = self.scripts[container_id]
        if not script:
            self.parked[container_id].set()
            await asyncio.Event().wait()
        batch = script.pop(0)
        if isinstance(batch, Exception):
            raise batch
        for line in batch:
            yield "stdout", line


async def test_log_collector_follows_reconnects_and_cancels() -> None:
    ts1 = "2026-12-05T10:00:01.000000000Z"
    ts2 = "2026-12-05T10:00:02.500000000Z"
    msg = '{"ts": "2026-12-05T10:00:01Z", "level": "ERROR", "msg": "timeout after 2003 ms"}'
    docker = FakeDocker(
        {
            "a": [
                [f"{ts1} {msg}"],
                DockerError("stream reset"),
                # replay from `since` = second of the last line: the old line is skipped
                [f"{ts1} {msg}", f"{ts2} plain WARN line"],
            ],
            "b": [],
        }
    )
    hits: list[LogTemplateHit] = []

    async def no_sleep(_: float) -> None:
        return None

    collector = LogCollector(
        docker,  # type: ignore[arg-type]
        LogTemplateMiner(),
        hits.append,
        clock=lambda: T0,
        sleep=no_sleep,
    )
    await collector.sync([container("a"), container("b"), container("c", running=False)])
    await asyncio.wait_for(docker.parked["a"].wait(), 2)
    await asyncio.wait_for(docker.parked["b"].wait(), 2)
    assert collector.followed == ["sentinel-orders-a", "sentinel-orders-b"]
    t0 = int(T0.timestamp())
    assert docker.calls[0] == ("a", t0 - 10)
    assert [c for c in docker.calls if c[0] == "a"][1:] == [
        ("a", t0 + 1),
        ("a", t0 + 1),
        ("a", t0 + 2),
    ]
    assert [(h.level, h.example) for h in hits] == [
        ("ERROR", "timeout after 2003 ms"),
        ("WARNING", "plain WARN line"),
    ]
    assert hits[1].ts == datetime(2026, 12, 5, 10, 0, 2, 500000, tzinfo=UTC)

    await collector.sync([container("a", running=False)])  # a stopped, b gone
    assert collector.followed == []
    await collector.stop()


def test_an_idle_stream_closed_by_the_proxy_is_not_a_failure() -> None:
    # Live: the socket proxy closes redis' quiet follow stream every ~10 min, which kept the
    # logs collector (and /api/health) "degraded" although nothing was wrong.
    from sentinel_brain.collectors.logs import idle_close

    closed = RuntimeError(
        "DockerError(\"log stream failed: RemoteProtocolError('peer closed connection without"
        " sending complete message body (incomplete chunked read)')\")"
    )
    assert idle_close(closed)
    assert not idle_close(RuntimeError("DockerError('404 no such container')"))
    assert not idle_close(PermissionError("socket proxy denied /containers/x/logs"))
