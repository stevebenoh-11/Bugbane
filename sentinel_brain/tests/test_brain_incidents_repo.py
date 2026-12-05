"""IncidentRepo on SQLite (migrated with Alembic): anomaly lifecycle, incidents, timeline, reads."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Connection, inspect, text

from sentinel_brain.agents.state_machine import InvalidTransition
from sentinel_brain.correlation.graph import BlastRadius
from sentinel_brain.db.incident_repo import IncidentRepo, NotFoundError
from sentinel_brain.db.migrate import alembic_config, current_revision, upgrade_to_head
from sentinel_brain.db.session import create_engine
from sentinel_brain.tests.incidents_support import (
    T0,
    assessment,
    at,
    candidate,
    migrated_repo,
    sqlite_url,
)

SUMMARY_KEYS = {
    "id",
    "title",
    "state",
    "severity",
    "priority_score",
    "priority_breakdown",
    "root_service",
    "category",
    "confidence",
    "affected_services",
    "opened_at",
    "resolved_at",
    "mttd_s",
    "mttr_s",
    "degraded_mode",
    "security_flag",
    "attempts",
    "tokens_used",
    "llm_cost_usd",
}
DETAIL_EXTRA_KEYS = {
    "timeline",
    "root_candidates",
    "anomalies",
    "evidence",
    "hypotheses",
    "rca_status",
    "missing_information",
    "plans",
    "actions",
    "approvals",
    "verifications",
    "kb_match",
    "feedback",
    "prediction",  # Phase 9 (D-065)
}
ANOMALY_KEYS = {
    "id",
    "service",
    "signal",
    "detector",
    "kind",
    "value",
    "baseline",
    "threshold",
    "score",
    "severity",
    "eta_s",
    "explanation",
    "started_at",
    "ended_at",
    "incident_id",
    "exhausts_at",  # Phase 9 (D-065)
}


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[IncidentRepo]:
    async with migrated_repo(tmp_path) as r:
        yield r


async def _three_anomaly_incident(repo: IncidentRepo) -> int:
    a1 = await repo.open_anomaly(
        candidate("inventory", "p95_ms", value=900.0, explanation="inventory p95 900 ms"), at(0)
    )
    a2 = await repo.open_anomaly(
        candidate("orders", "p95_ms", value=1200.0, explanation="orders p95 1200 ms"), at(5)
    )
    a3 = await repo.open_anomaly(
        candidate("gateway", "error_rate", value=0.2, explanation="gateway errors 20%"), at(10)
    )
    ref = await repo.create_incident(assessment(), [a3.id, a1.id, a2.id], at(12), mttd_s=12.0)
    return ref.id


# --- migration -------------------------------------------------------------------------------


def _schema(conn: Connection) -> dict[str, Any]:
    insp = inspect(conn)
    return {
        "event_cols": {c["name"] for c in insp.get_columns("incident_events")},
        "event_indexes": {
            i["name"]: i["column_names"] for i in insp.get_indexes("incident_events")
        },
        "event_fks": [
            (f["referred_table"], f["options"]) for f in insp.get_foreign_keys("incident_events")
        ],
        "incident_cols": {c["name"]: c for c in insp.get_columns("incidents")},
    }


async def test_migration_0002_adds_timeline_table_and_root_candidates(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path)

    def to_0001() -> None:
        async def run() -> None:
            engine = create_engine(url)
            try:
                async with engine.begin() as conn:

                    def up(sync_conn: Connection) -> None:
                        cfg = alembic_config(url)
                        cfg.attributes["connection"] = sync_conn
                        command.upgrade(cfg, "0001")

                    await conn.run_sync(up)
                    await conn.execute(
                        text(
                            "INSERT INTO incidents (title, state, severity, priority_score, "
                            "priority_breakdown, affected_services, opened_at, degraded_mode, "
                            "security_flag, attempts, tokens_used, llm_cost_usd) VALUES "
                            "('old', 'OPEN', 'warning', 1, '{}', '[]', '2026-12-05 10:00:00', "
                            "0, 0, 0, 0, 0)"
                        )
                    )
            finally:
                await engine.dispose()

        asyncio.run(run())

    await asyncio.to_thread(to_0001)
    assert await asyncio.to_thread(current_revision, url) == "0001"
    await asyncio.to_thread(upgrade_to_head, url)
    assert await asyncio.to_thread(current_revision, url) == "0004"

    engine = create_engine(url)
    try:
        async with engine.connect() as conn:
            schema = await conn.run_sync(_schema)
    finally:
        await engine.dispose()
    assert schema["event_cols"] == {"id", "incident_id", "ts", "kind", "message", "ref"}
    assert schema["event_indexes"]["ix_incident_events_incident_id_ts"] == ["incident_id", "ts"]
    assert schema["event_fks"] == [("incidents", {"ondelete": "CASCADE"})]
    assert schema["incident_cols"]["root_candidates"]["nullable"] is True

    async with migrated_repo(tmp_path) as repo:  # pre-existing row survives with NULL candidates
        detail = await repo.incident_detail(1)
    assert detail.title == "old"
    assert detail.root_candidates == []
    assert detail.timeline == []


# --- anomalies -------------------------------------------------------------------------------


async def test_open_update_close_anomaly_round_trip(repo: IncidentRepo) -> None:
    c = candidate(
        "orders",
        "mem_mb",
        detector="predictive",
        kind="predicted",
        value=171.0,
        threshold=300.0,
        eta_s=220.0,
        explanation="Memory rising 0.5 MB/s",
        details={"slope": 0.5},
    )
    ref = await repo.open_anomaly(c, T0)
    assert ref.id == 1
    assert (ref.service, ref.signal, ref.detector, ref.kind) == (
        "orders",
        "mem_mb",
        "predictive",
        "predicted",
    )
    assert ref.started_at == T0
    assert ref.is_open

    out = (await repo.anomaly_out(ref.id)).model_dump()
    assert set(out) == ANOMALY_KEYS
    assert out == {
        "id": "AN-0001",
        "service": "orders",
        "signal": "mem_mb",
        "detector": "predictive",
        "kind": "predicted",
        "value": 171.0,
        "baseline": {"mean": 80.0, "std": 3.0},
        "threshold": 300.0,
        "score": 0.91,
        "severity": "critical",
        "eta_s": 220.0,
        "explanation": "Memory rising 0.5 MB/s",
        "started_at": "2026-12-05T10:15:30Z",
        "ended_at": None,
        "incident_id": None,
        "exhausts_at": "2026-12-05T10:19:10Z",  # Phase 9: start (no computed_at) + eta
    }

    updated = await repo.update_anomaly(
        ref.id,
        candidate(
            "orders",
            "mem_mb",
            detector="predictive",
            kind="predicted",
            value=200.0,
            severity="warning",
            score=0.5,
            eta_s=100.0,
            baseline_mean=None,
            explanation="Memory rising faster",
        ),
    )
    assert updated.severity == "warning"
    assert updated.score == 0.5
    out2 = await repo.anomaly_out(ref.id)
    assert out2.value == 200.0
    assert out2.baseline is None
    assert out2.eta_s == 100.0
    assert out2.explanation == "Memory rising faster"

    closed = await repo.close_anomaly(ref.id, at(60))
    assert closed.ended_at == at(60)
    assert not closed.is_open
    assert (await repo.anomaly_out(ref.id)).ended_at == "2026-12-05T10:16:30Z"


async def test_observed_anomaly_has_null_eta(repo: IncidentRepo) -> None:
    ref = await repo.open_anomaly(candidate(eta_s=99.0), T0)
    assert (await repo.anomaly_out(ref.id)).eta_s is None


async def test_unknown_anomaly_raises_not_found(repo: IncidentRepo) -> None:
    with pytest.raises(NotFoundError):
        await repo.update_anomaly(42, candidate())
    with pytest.raises(NotFoundError):
        await repo.close_anomaly(42, T0)
    with pytest.raises(NotFoundError):
        await repo.anomaly_out(42)


async def test_close_all_open_anomalies(repo: IncidentRepo) -> None:
    a = await repo.open_anomaly(candidate("orders"), at(0))
    b = await repo.open_anomaly(candidate("payments"), at(1))
    c = await repo.open_anomaly(candidate("gateway"), at(2))
    await repo.close_anomaly(b.id, at(3))
    assert await repo.close_all_open_anomalies(at(100)) == 2
    assert await repo.close_all_open_anomalies(at(200)) == 0
    assert (await repo.anomaly_out(a.id)).ended_at == "2026-12-05T10:17:10Z"
    assert (await repo.anomaly_out(b.id)).ended_at == "2026-12-05T10:15:33Z"
    assert (await repo.anomaly_out(c.id)).ended_at == "2026-12-05T10:17:10Z"


async def test_list_anomalies_filters_order_and_pagination(repo: IncidentRepo) -> None:
    ids = []
    for i, svc in enumerate(["orders", "payments", "orders", "gateway", "orders"]):
        ids.append((await repo.open_anomaly(candidate(svc), at(i * 10))).id)
    await repo.close_anomaly(ids[0], at(100))

    items, total = await repo.list_anomalies(limit=50, offset=0)
    assert total == 5
    assert [a.id for a in items] == ["AN-0005", "AN-0004", "AN-0003", "AN-0002", "AN-0001"]

    items, total = await repo.list_anomalies(open_only=True, service="orders", limit=50, offset=0)
    assert total == 2
    assert [a.id for a in items] == ["AN-0005", "AN-0003"]

    items, total = await repo.list_anomalies(open_only=False, limit=50, offset=0)
    assert (total, [a.id for a in items]) == (1, ["AN-0001"])

    items, total = await repo.list_anomalies(limit=2, offset=2)
    assert total == 5
    assert [a.id for a in items] == ["AN-0003", "AN-0002"]

    items, total = await repo.list_anomalies(service="nope", limit=50, offset=0)
    assert (items, total) == ([], 0)


# --- incidents -------------------------------------------------------------------------------


async def test_create_incident_with_three_anomalies_summary_and_detail(repo: IncidentRepo) -> None:
    incident_id = await _three_anomaly_incident(repo)
    assert incident_id == 1

    summary = (await repo.incident_summary(incident_id)).model_dump()
    assert set(summary) == SUMMARY_KEYS
    assert summary == {
        "id": "INC-0001",
        "title": "inventory latency spike cascading to orders, gateway",
        "state": "OPEN",
        "severity": "critical",
        "priority_score": 82.0,
        "priority_breakdown": {
            "severity": 35.0,
            "criticality": 18.75,
            "blast_radius": 8.3,
            "user_facing": 20.0,
        },
        "root_service": "inventory",
        "category": "dependency_failure",
        "confidence": None,
        "affected_services": ["inventory", "gateway", "orders"],
        "opened_at": "2026-12-05T10:15:42Z",
        "resolved_at": None,
        "mttd_s": 12.0,
        "mttr_s": None,
        "degraded_mode": False,
        "security_flag": False,
        "attempts": 0,
        "tokens_used": 0,
        "llm_cost_usd": 0.0,
    }

    detail = (await repo.incident_detail(incident_id)).model_dump()
    assert set(detail) == SUMMARY_KEYS | DETAIL_EXTRA_KEYS
    assert {k: detail[k] for k in SUMMARY_KEYS} == summary
    assert detail["timeline"] == [
        {
            "ts": "2026-12-05T10:15:30Z",
            "kind": "detected",
            "message": "inventory p95 900 ms",
            "ref": "AN-0001",
        },
        {
            "ts": "2026-12-05T10:15:35Z",
            "kind": "detected",
            "message": "orders p95 1200 ms",
            "ref": "AN-0002",
        },
        {
            "ts": "2026-12-05T10:15:40Z",
            "kind": "detected",
            "message": "gateway errors 20%",
            "ref": "AN-0003",
        },
        {
            "ts": "2026-12-05T10:15:42Z",
            "kind": "correlated",
            "message": "3 anomalies grouped; root candidate inventory",
            "ref": None,
        },
    ]
    assert detail["root_candidates"] == [
        {
            "service": "inventory",
            "rank": 1,
            "score": 0.9,
            "reasons": ["earliest anomaly", "downstream-most"],
        },
        {"service": "orders", "rank": 2, "score": 0.4, "reasons": ["calls inventory"]},
    ]
    assert [a["id"] for a in detail["anomalies"]] == ["AN-0001", "AN-0002", "AN-0003"]
    assert all(set(a) == ANOMALY_KEYS for a in detail["anomalies"])
    assert {a["incident_id"] for a in detail["anomalies"]} == {"INC-0001"}
    for empty in (
        "evidence",
        "hypotheses",
        "missing_information",
        "plans",
        "actions",
        "approvals",
        "verifications",
    ):
        assert detail[empty] == []
    assert detail["rca_status"] is None
    assert detail["kb_match"] is None
    assert detail["feedback"] == {"rating": None}


async def test_create_incident_returns_ref_and_rejects_unknown_anomaly(repo: IncidentRepo) -> None:
    a = await repo.open_anomaly(candidate("orders"), T0)
    ref = await repo.create_incident(assessment(root=None), [a.id], at(1), mttd_s=None)
    assert ref.state == "OPEN"
    assert ref.opened_at == at(1)
    assert [x.id for x in ref.anomalies] == [a.id]
    assert ref.services == frozenset({"orders"})
    detail = await repo.incident_detail(ref.id)
    assert detail.timeline[-1].message == "1 anomaly grouped; no root candidate"

    with pytest.raises(NotFoundError):
        await repo.create_incident(assessment(), [a.id, 999], at(2), mttd_s=None)
    _, total = await repo.list_incidents(limit=50, offset=0)
    assert total == 1  # the failed create left nothing behind


async def test_attach_anomaly_links_and_adds_timeline_once(repo: IncidentRepo) -> None:
    incident_id = await _three_anomaly_incident(repo)
    extra = await repo.open_anomaly(
        candidate("payments", "p95_ms", explanation="payments p95 high", severity="info"), at(20)
    )
    await repo.attach_anomaly(incident_id, extra.id, at(21))
    await repo.attach_anomaly(incident_id, extra.id, at(22))  # idempotent

    detail = await repo.incident_detail(incident_id)
    assert [a.id for a in detail.anomalies][-1] == "AN-0004"
    assert detail.timeline[-1].model_dump() == {
        "ts": "2026-12-05T10:15:51Z",
        "kind": "detected",
        "message": "payments p95 high",
        "ref": "AN-0004",
    }
    assert len(detail.timeline) == 5
    assert (await repo.anomaly_out(extra.id)).incident_id == "INC-0001"

    (active,) = await repo.active_incidents()
    assert {a.service for a in active.anomalies} == {"inventory", "orders", "gateway", "payments"}

    with pytest.raises(NotFoundError):
        await repo.attach_anomaly(99, extra.id, at(30))


async def test_save_assessment_updates_fields(repo: IncidentRepo) -> None:
    incident_id = await _three_anomaly_incident(repo)
    await repo.save_assessment(
        incident_id,
        assessment(title="x" * 300, root="orders", affected=("orders", "gateway"), priority=95.5),
    )
    s = await repo.incident_summary(incident_id)
    assert s.title == "x" * 255
    assert s.root_service == "orders"
    assert s.affected_services == ["orders", "gateway"]
    assert s.priority_score == 95.5
    assert s.state == "OPEN"


async def test_add_timeline_validates_kind_and_truncates(repo: IncidentRepo) -> None:
    incident_id = await _three_anomaly_incident(repo)
    await repo.add_timeline(incident_id, at(30), "security_flag", "m" * 600, ref="EV-0001")
    last = (await repo.incident_detail(incident_id)).timeline[-1]
    assert (last.kind, last.ref, len(last.message)) == ("security_flag", "EV-0001", 500)
    with pytest.raises(ValueError, match="unknown timeline kind"):
        await repo.add_timeline(incident_id, at(31), "bogus", "x")
    with pytest.raises(NotFoundError):
        await repo.add_timeline(99, at(31), "detected", "x")


async def test_transition_open_to_resolved_sets_mttr(repo: IncidentRepo) -> None:
    incident_id = await _three_anomaly_incident(repo)  # opened at +12 s
    await repo.transition(incident_id, "RESOLVED", at(102.5), "symptoms cleared without action")
    s = await repo.incident_summary(incident_id)
    assert s.state == "RESOLVED"
    assert s.resolved_at == "2026-12-05T10:17:12Z"
    assert s.mttr_s == 90.5
    last = (await repo.incident_detail(incident_id)).timeline[-1]
    assert (last.kind, last.message) == ("resolved", "symptoms cleared without action")
    assert await repo.active_incidents() == []


async def test_transition_path_writes_mapped_kinds(repo: IncidentRepo) -> None:
    incident_id = await _three_anomaly_incident(repo)
    path = ["INVESTIGATING", "DIAGNOSED", "AWAITING_APPROVAL", "REMEDIATING", "VERIFYING"]
    for i, state in enumerate(path):
        await repo.transition(incident_id, state, at(20 + i), f"to {state}")
    await repo.transition(incident_id, "ESCALATED", at(30), "giving up", kind="verification_failed")
    detail = await repo.incident_detail(incident_id)
    assert detail.state == "ESCALATED"
    assert detail.resolved_at is None
    assert detail.mttr_s is None
    assert [t.kind for t in detail.timeline[4:]] == [
        "investigating",
        "diagnosed",
        "approval_requested",
        "executed",
        "verifying",
        "verification_failed",
    ]


async def test_invalid_transition_raises_and_writes_nothing(repo: IncidentRepo) -> None:
    incident_id = await _three_anomaly_incident(repo)
    with pytest.raises(InvalidTransition):
        await repo.transition(incident_id, "VERIFYING", at(20), "skip ahead")
    detail = await repo.incident_detail(incident_id)
    assert detail.state == "OPEN"
    assert len(detail.timeline) == 4
    await repo.transition(incident_id, "FAILED", at(21), "executor down")
    with pytest.raises(InvalidTransition, match="terminal"):
        await repo.transition(incident_id, "INVESTIGATING", at(22), "again")
    with pytest.raises(NotFoundError):
        await repo.transition(99, "INVESTIGATING", at(22), "x")


async def test_active_incidents_excludes_terminal(repo: IncidentRepo) -> None:
    first = await _three_anomaly_incident(repo)
    b = await repo.open_anomaly(candidate("payments"), at(50))
    second = (await repo.create_incident(assessment(), [b.id], at(51), mttd_s=1.0)).id
    await repo.transition(second, "INVESTIGATING", at(52), "investigating")

    active = await repo.active_incidents()
    assert [(r.id, r.state) for r in active] == [(first, "OPEN"), (second, "INVESTIGATING")]
    assert [a.id for a in active[0].anomalies] == [1, 2, 3]
    assert active[0].services == frozenset({"inventory", "orders", "gateway"})

    await repo.transition(first, "RESOLVED", at(60), "cleared")
    assert [r.id for r in await repo.active_incidents()] == [second]


async def _incidents_for_listing(repo: IncidentRepo) -> None:
    """INC-1 p50 OPEN @0, INC-2 p90 RESOLVED @10, INC-3 p50 INVESTIGATING @20,
    INC-4 p70 OPEN @30."""
    specs = [
        (50.0, "orders", ("orders", "gateway"), 0),
        (90.0, "payments", ("payments", "orders", "gateway"), 10),
        (50.0, "inventory", ("inventory", "orders"), 20),
        (70.0, "redis", ("redis",), 30),
    ]
    for priority, root, affected, t in specs:
        an = await repo.open_anomaly(candidate(root), at(t))
        await repo.create_incident(
            assessment(root=root, affected=affected, priority=priority), [an.id], at(t), mttd_s=0.0
        )
    await repo.transition(2, "RESOLVED", at(40), "cleared")
    await repo.transition(3, "INVESTIGATING", at(41), "investigating")


async def test_list_incidents_ordering_filters_pagination(repo: IncidentRepo) -> None:
    await _incidents_for_listing(repo)

    items, total = await repo.list_incidents(sort="priority", limit=50, offset=0)
    assert total == 4
    assert [i.id for i in items] == ["INC-0002", "INC-0004", "INC-0003", "INC-0001"]

    items, _ = await repo.list_incidents(sort="opened_at", limit=50, offset=0)
    assert [i.id for i in items] == ["INC-0004", "INC-0003", "INC-0002", "INC-0001"]

    items, total = await repo.list_incidents(states=["OPEN", "INVESTIGATING"], limit=50, offset=0)
    assert total == 3
    assert [i.id for i in items] == ["INC-0004", "INC-0003", "INC-0001"]

    items, total = await repo.list_incidents(states=["OPEN"], limit=1, offset=1)
    assert total == 2
    assert [i.id for i in items] == ["INC-0001"]


async def test_open_incident_index_and_top_blast_radius(repo: IncidentRepo) -> None:
    assert await repo.open_incident_index() == {}
    assert await repo.top_blast_radius() is None

    await _incidents_for_listing(repo)
    # Active by priority: INC-4 (70, redis), INC-3 (50 @20, inventory+orders), INC-1 (50 @0).
    assert await repo.open_incident_index() == {
        "redis": "INC-0004",
        "inventory": "INC-0003",
        "orders": "INC-0003",
        "gateway": "INC-0001",
    }
    assert await repo.top_blast_radius() == BlastRadius(
        incident_id="INC-0004", root="redis", affected=[]
    )
    await repo.transition(4, "ESCALATED", at(50), "escalated")
    assert await repo.top_blast_radius() == BlastRadius(
        incident_id="INC-0003", root="inventory", affected=["orders"]
    )


async def test_unknown_incident_reads_raise_not_found(repo: IncidentRepo) -> None:
    with pytest.raises(NotFoundError):
        await repo.incident_summary(1)
    with pytest.raises(NotFoundError):
        await repo.incident_detail(1)
    with pytest.raises(NotFoundError):
        await repo.save_assessment(1, assessment())
