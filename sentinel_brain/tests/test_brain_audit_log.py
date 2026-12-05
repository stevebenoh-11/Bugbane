"""Hash-chained audit log on SQLite migrated with Alembic (BUILD_PLAN 8.11, D-011)."""

from __future__ import annotations

import asyncio
import hashlib
import itertools
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel_brain.audit.log import (
    AuditPayloadError,
    HashChainAuditLog,
    entry_hash,
    format_ts,
)
from sentinel_brain.db.migrate import upgrade_to_head
from sentinel_brain.db.session import create_engine, make_sessionmaker
from sentinel_brain.policy.model import GENESIS_HASH
from sentinel_brain.policy.tickets import canonical_json

T0 = datetime(2026, 12, 5, 10, 15, 30, 123456, tzinfo=UTC)


class StepClock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        self.now += timedelta(milliseconds=1)
        return self.now


@pytest.fixture
async def engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    url = f"sqlite+aiosqlite:///{tmp_path}/audit.db"
    await asyncio.to_thread(upgrade_to_head, url)
    eng = create_engine(url)
    try:
        yield eng
    finally:
        await eng.dispose()


@pytest.fixture
def audit(engine: AsyncEngine) -> HashChainAuditLog:
    return HashChainAuditLog(make_sessionmaker(engine), clock=StepClock())


async def _fill(audit: HashChainAuditLog, n: int) -> None:
    for i in range(n):
        await audit.append("policy", "policy.decision", {"i": i, "outcome": "auto"})


def test_hash_formula_matches_api_doc() -> None:
    body = {
        "seq": 1,
        "ts": "2026-12-05T10:15:30.123456Z",
        "actor": "monitor",
        "event": "anomaly.detected",
        "payload": {"anomaly_id": "AN-0012"},
    }
    expected = hashlib.sha256(GENESIS_HASH.encode() + canonical_json(body)).hexdigest()
    got = entry_hash(GENESIS_HASH, 1, T0, "monitor", "anomaly.detected", {"anomaly_id": "AN-0012"})
    assert got == expected
    ist = timezone(timedelta(hours=5, minutes=30))
    assert format_ts(T0.astimezone(ist)) == "2026-12-05T10:15:30.123456Z"


async def test_append_links_chain_and_verifies(audit: HashChainAuditLog) -> None:
    first = await audit.append("monitor", "anomaly.detected", {"anomaly_id": "AN-0012"})
    second = await audit.append("policy", "policy.decision", {"outcome": "auto", "tier": "T1"})
    assert (first.seq, second.seq) == (1, 2)
    assert first.prev_hash == GENESIS_HASH
    assert second.prev_hash == first.hash
    assert first.hash == entry_hash(
        GENESIS_HASH, 1, first.ts, "monitor", "anomaly.detected", {"anomaly_id": "AN-0012"}
    )
    result = await audit.verify()
    assert (result.intact, result.entries, result.first_bad_seq) == (True, 2, None)
    assert result.checked_at.tzinfo is not None


async def test_empty_log_is_intact(audit: HashChainAuditLog) -> None:
    result = await audit.verify()
    assert (result.intact, result.entries, result.first_bad_seq) == (True, 0, None)
    assert await audit.list() == ([], 0)


async def test_ts_microseconds_survive_round_trip(audit: HashChainAuditLog) -> None:
    ts = datetime(2026, 12, 5, 10, 15, 30, 999999, tzinfo=timezone(timedelta(hours=-3)))
    written = await audit.append("system", "brain.started", {}, ts=ts)
    assert written.ts == ts and written.ts.tzinfo == UTC
    (read,), _ = await audit.list()
    assert read.ts == ts
    assert read == written
    assert (await audit.verify()).intact


async def test_payload_round_trip_and_rejections(audit: HashChainAuditLog) -> None:
    entry = await audit.append("executor", "action.executed", {"t": (1, 2), "u": "é", "f": 0.1})
    assert entry.payload == {"t": [1, 2], "u": "é", "f": 0.1}
    for bad in ({"x": float("nan")}, {"x": float("inf")}, {"x": object()}, {1: "a", "b": 2}):
        with pytest.raises(AuditPayloadError):
            await audit.append("system", "bad", bad)  # type: ignore[arg-type]
    with pytest.raises(AuditPayloadError):
        await audit.append("", "x", {})
    with pytest.raises(AuditPayloadError):
        await audit.append("system", "e" * 65, {})
    with pytest.raises(ValueError, match="naive"):
        await audit.append("system", "x", {}, ts=datetime(2026, 12, 5))
    assert (await audit.list())[1] == 1
    assert (await audit.verify()).intact


async def test_concurrent_appends_keep_chain(audit: HashChainAuditLog) -> None:
    entries = await asyncio.gather(
        *(audit.append("investigator", "tool.called", {"n": n}) for n in range(50))
    )
    assert sorted(e.seq for e in entries) == list(range(1, 51))
    result = await audit.verify()
    assert (result.intact, result.entries) == (True, 50)
    items, total = await audit.list(limit=100)
    assert total == 50
    assert [e.seq for e in items] == list(range(1, 51))
    for prev, cur in itertools.pairwise(items):
        assert cur.prev_hash == prev.hash


async def test_tampered_payload_detected(audit: HashChainAuditLog, engine: AsyncEngine) -> None:
    await _fill(audit, 6)
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE audit_log SET payload = :p WHERE seq = 4"),
            {"p": '{"i": 3, "outcome": "deny"}'},
        )
    result = await audit.verify()
    assert (result.intact, result.entries, result.first_bad_seq) == (False, 6, 4)


async def test_tampered_actor_or_ts_detected(audit: HashChainAuditLog, engine: AsyncEngine) -> None:
    await _fill(audit, 3)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE audit_log SET actor = 'user:mallory' WHERE seq = 2"))
    assert (await audit.verify()).first_bad_seq == 2


async def test_deleted_middle_row_detected(audit: HashChainAuditLog, engine: AsyncEngine) -> None:
    await _fill(audit, 5)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM audit_log WHERE seq = 3"))
    result = await audit.verify()
    assert (result.intact, result.entries, result.first_bad_seq) == (False, 4, 4)


async def test_deleted_first_row_detected(audit: HashChainAuditLog, engine: AsyncEngine) -> None:
    await _fill(audit, 3)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM audit_log WHERE seq = 1"))
    assert (await audit.verify()).first_bad_seq == 2


async def test_rehashed_row_breaks_next_link(audit: HashChainAuditLog, engine: AsyncEngine) -> None:
    """An attacker who also recomputes the tampered row's own hash still breaks the next link."""
    await _fill(audit, 4)
    (row,), _ = await audit.list(limit=1, after_seq=1)
    forged = entry_hash(row.prev_hash, 2, row.ts, row.actor, row.event, {"i": 1, "outcome": "x"})
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE audit_log SET payload = :p, hash = :h WHERE seq = 2"),
            {"p": '{"i": 1, "outcome": "x"}', "h": forged},
        )
    assert (await audit.verify()).first_bad_seq == 3


async def test_verify_spans_batches(
    audit: HashChainAuditLog, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sentinel_brain.audit.log._VERIFY_BATCH", 4)
    await _fill(audit, 11)
    assert (await audit.verify()).intact
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE audit_log SET event = 'x' WHERE seq = 9"))
    assert (await audit.verify()).first_bad_seq == 9


async def test_list_pagination(audit: HashChainAuditLog) -> None:
    await _fill(audit, 7)
    page, total = await audit.list(limit=3)
    assert total == 7
    assert [e.seq for e in page] == [1, 2, 3]
    page, total = await audit.list(limit=3, after_seq=page[-1].seq)
    assert [e.seq for e in page] == [4, 5, 6]
    page, _ = await audit.list(limit=3, after_seq=6)
    assert [e.seq for e in page] == [7]
    assert (await audit.list(after_seq=7))[0] == []
    assert page[0].payload == {"i": 6, "outcome": "auto"}
    assert page[0].ts.tzinfo is not None
    with pytest.raises(ValueError, match="limit"):
        await audit.list(limit=0)
