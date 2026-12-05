"""Phase 4 persistence on SQLite: migration 0003, evidence, diagnosis, agent trace, LLM calls."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Connection, inspect, select, text

from sentinel_brain.bus import EventBus
from sentinel_brain.db.incident_repo import IncidentRepo, NotFoundError
from sentinel_brain.db.migrate import alembic_config, current_revision, upgrade_to_head
from sentinel_brain.db.models import LLMCall
from sentinel_brain.db.session import create_engine
from sentinel_brain.investigation.model import (
    QUARANTINE_TEXT,
    Diagnosis,
    EvidenceDraft,
    ScoredHypothesis,
    TraceStep,
    VerifiedClaim,
)
from sentinel_brain.investigation.trace import RepoTraceSink
from sentinel_brain.llm.gateway import LLMCallRecord
from sentinel_brain.tests.incidents_support import (
    assessment,
    at,
    candidate,
    migrated_repo,
    sqlite_url,
)


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[IncidentRepo]:
    async with migrated_repo(tmp_path) as r:
        yield r


async def _incident(repo: IncidentRepo) -> int:
    a1 = await repo.open_anomaly(candidate("orders", "mem_mb", explanation="orders mem 171"), at(0))
    return (await repo.create_incident(assessment(), [a1.id], at(2), mttd_s=2.0)).id


DRAFTS = [
    EvidenceDraft(
        kind="metric",
        source="prometheus:mem_mb{service=orders}",
        summary="orders memory 80 -> 171 MB",
        payload={"values": {"mem_mb": 171.0}, "entities": ["orders"]},
        service="orders",
    ),
    EvidenceDraft(
        kind="log",
        source="logs:orders",
        summary=QUARANTINE_TEXT,
        payload={"lines": ["db timeout", QUARANTINE_TEXT], "count": 2, "level": "ERROR"},
        quarantined=True,
        service="orders",
    ),
]


def _hyp(rank: int, root: str, status: Any, conf: float) -> ScoredHypothesis:
    return ScoredHypothesis(
        rank=rank,
        root_service=root,
        category="resource_exhaustion",
        explanation=f"{root} leaks memory.",
        evidence_ids=("EV-0001", "EV-0002"),
        claims=(
            VerifiedClaim("mem 171 MB", "EV-0001", "orders", 171.0, True),
            VerifiedClaim(
                "image orders:v1.7",
                "EV-0001",
                "orders:v1.7",
                None,
                False,
                "entity not in inventory",
            ),
        ),
        llm_confidence=0.9,
        grounding_score=0.5,
        heuristic_agreement=1.0,
        kb_match=None,
        final_confidence=conf,
        status=status,
    )


def _diagnosis(**kw: Any) -> Diagnosis:
    base = Diagnosis(
        rca_status="CONCLUSIVE",
        summary="orders is leaking memory.",
        hypotheses=(_hyp(1, "orders", "accepted", 0.84), _hyp(2, "billing", "rejected", 0.3)),
        missing_information=(),
        degraded_mode=False,
        tokens_used=999,
        cost_usd=0.5,
    )
    return replace(base, **kw)


# --- migration ---------------------------------------------------------------------------------


def _schema(conn: Connection) -> dict[str, Any]:
    insp = inspect(conn)
    return {
        "trace_cols": {c["name"] for c in insp.get_columns("agent_trace")},
        "trace_uniques": [u["column_names"] for u in insp.get_unique_constraints("agent_trace")],
        "trace_fks": [
            (f["referred_table"], f["options"]) for f in insp.get_foreign_keys("agent_trace")
        ],
        "incident_cols": {c["name"] for c in insp.get_columns("incidents")},
        "evidence_cols": {c["name"] for c in insp.get_columns("evidence")},
        "llm_cols": {c["name"] for c in insp.get_columns("llm_calls")},
    }  # fmt: skip


async def test_migration_0003_from_0002_keeps_rows(tmp_path: Path) -> None:
    url = sqlite_url(tmp_path)

    def to_0002() -> None:
        async def run() -> None:
            engine = create_engine(url)
            try:
                async with engine.begin() as conn:

                    def up(sync_conn: Connection) -> None:
                        cfg = alembic_config(url)
                        cfg.attributes["connection"] = sync_conn
                        command.upgrade(cfg, "0002")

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

    await asyncio.to_thread(to_0002)
    await asyncio.to_thread(upgrade_to_head, url)
    assert await asyncio.to_thread(current_revision, url) == "0004"
    engine = create_engine(url)
    try:
        async with engine.connect() as conn:
            schema = await conn.run_sync(_schema)
    finally:
        await engine.dispose()
    assert schema["trace_cols"] == {
        "id", "incident_id", "seq", "ts", "agent", "step", "input_summary", "output_summary",
        "duration_ms", "model", "tokens_in", "tokens_out", "ok",
    }  # fmt: skip
    assert schema["trace_uniques"] == [["incident_id", "seq"]]
    assert schema["trace_fks"] == [("incidents", {"ondelete": "CASCADE"})]
    assert {"rca_summary", "missing_information", "degraded_reason"} <= schema["incident_cols"]
    assert "service" in schema["evidence_cols"]
    assert {"prompt_version", "error"} <= schema["llm_cols"]

    async with migrated_repo(tmp_path) as repo:
        detail = await repo.incident_detail(1)
        assert (detail.evidence, detail.hypotheses, detail.missing_information) == ([], [], [])
        assert await repo.list_trace(1) == ([], 0)


# --- evidence ----------------------------------------------------------------------------------


async def test_add_and_list_evidence_with_quarantine(repo: IncidentRepo) -> None:
    inc = await _incident(repo)
    items = await repo.add_evidence(inc, DRAFTS, captured_at=at(10))
    assert [i.ref for i in items] == ["EV-0001", "EV-0002"]
    assert items[0].payload == DRAFTS[0].payload
    assert items[0].service == "orders"
    marker = "[QUARANTINED: suspicious instruction-like content, id EV-0002]"
    assert items[1].payload == {"lines": ["db timeout", marker], "count": 2, "level": "ERROR"}
    assert items[1].summary == marker
    assert await repo.list_evidence(inc) == items
    assert await repo.add_evidence(inc, []) == []

    detail = await repo.incident_detail(inc)
    assert detail.security_flag is True
    assert detail.evidence[0] == {
        "id": "EV-0001",
        "kind": "metric",
        "source": "prometheus:mem_mb{service=orders}",
        "summary": "orders memory 80 -> 171 MB",
        "payload": {"values": {"mem_mb": 171.0}, "entities": ["orders"]},
        "captured_at": "2026-12-05T10:15:40Z",
        "quarantined": False,
    }
    assert detail.evidence[1]["quarantined"] is True


async def test_evidence_for_unknown_incident_raises(repo: IncidentRepo) -> None:
    with pytest.raises(NotFoundError):
        await repo.add_evidence(99, DRAFTS)
    with pytest.raises(NotFoundError):
        await repo.list_evidence(99)


async def test_anomaly_explanations(repo: IncidentRepo) -> None:
    inc = await _incident(repo)
    assert await repo.anomaly_explanations(inc) == {1: "orders mem 171"}


# --- diagnosis ---------------------------------------------------------------------------------


async def test_save_diagnosis_round_trip(repo: IncidentRepo) -> None:
    inc = await _incident(repo)
    await repo.add_evidence(inc, DRAFTS[:1])
    ids = await repo.save_diagnosis(inc, _diagnosis())
    assert ids == [1, 2]

    detail = await repo.incident_detail(inc)
    assert (detail.root_service, detail.category, detail.confidence) == (
        "orders",
        "resource_exhaustion",
        0.84,
    )
    assert detail.rca_status == "CONCLUSIVE"
    assert detail.missing_information == []
    assert detail.degraded_mode is False
    assert detail.security_flag is False
    assert (detail.tokens_used, detail.llm_cost_usd) == (0, 0.0)  # only record_llm_call counts
    assert [h["id"] for h in detail.hypotheses] == ["HYP-0001", "HYP-0002"]
    top = detail.hypotheses[0]
    assert top == {
        "id": "HYP-0001",
        "rank": 1,
        "root_service": "orders",
        "category": "resource_exhaustion",
        "explanation": "orders leaks memory.",
        "evidence_ids": ["EV-0001", "EV-0002"],
        "claims": [
            {"text": "mem 171 MB", "evidence_id": "EV-0001", "entity": "orders", "value": 171.0,
             "verified": True, "reason": None},
            {"text": "image orders:v1.7", "evidence_id": "EV-0001", "entity": "orders:v1.7",
             "value": None, "verified": False, "reason": "entity not in inventory"},
        ],
        "llm_confidence": 0.9,
        "grounding_score": 0.5,
        "heuristic_agreement": 1.0,
        "kb_match": None,
        "final_confidence": 0.84,
        "status": "accepted",
    }  # fmt: skip


async def test_save_diagnosis_replaces_and_keeps_root_without_accepted(repo: IncidentRepo) -> None:
    inc = await _incident(repo)
    await repo.add_evidence(inc, DRAFTS)  # quarantined evidence -> security flag
    await repo.save_diagnosis(inc, _diagnosis())
    degraded = _diagnosis(
        rca_status="INCONCLUSIVE",
        hypotheses=(_hyp(1, "billing", "rejected", 0.2),),
        missing_information=("heap dump",),
        degraded_mode=True,
        degraded_reason="circuit_open",
    )
    (new_id,) = await repo.save_diagnosis(inc, degraded)
    detail = await repo.incident_detail(inc)
    assert [h["id"] for h in detail.hypotheses] == [f"HYP-{new_id:04d}"]
    assert detail.hypotheses[0]["root_service"] == "billing"
    assert detail.root_service == "orders"  # kept from the previous accepted hypothesis
    assert detail.rca_status == "INCONCLUSIVE"
    assert detail.missing_information == ["heap dump"]
    assert detail.degraded_mode is True
    assert detail.security_flag is True
    with pytest.raises(NotFoundError):
        await repo.save_diagnosis(99, degraded)


# --- trace -------------------------------------------------------------------------------------


def _step(n: int, **kw: Any) -> TraceStep:
    base = TraceStep(
        agent="investigator",
        step="tool_call:get_logs",
        input_summary=f"call {n}",
        output_summary="12 lines -> EV-0034",
        duration_ms=41.04,
    )
    return replace(base, **kw)


async def test_trace_seq_per_incident_and_pagination(repo: IncidentRepo) -> None:
    inc1 = await _incident(repo)
    inc2 = await _incident(repo)
    first = await repo.add_trace(inc1, _step(1), at(20))
    assert first == {
        "seq": 1,
        "ts": "2026-12-05T10:15:50Z",
        "agent": "investigator",
        "step": "tool_call:get_logs",
        "input_summary": "call 1",
        "output_summary": "12 lines -> EV-0034",
        "duration_ms": 41.0,
        "model": None,
        "tokens_in": 0,
        "tokens_out": 0,
        "ok": True,
    }
    await repo.add_trace(inc1, _step(2, agent="diagnoser", model="m", tokens_in=5), at(21))
    assert (await repo.add_trace(inc2, _step(1), at(22)))["seq"] == 1
    await asyncio.gather(*(repo.add_trace(inc1, _step(n), at(23)) for n in range(3, 6)))

    items, total = await repo.list_trace(inc1)
    assert total == 5
    assert [i["seq"] for i in items] == [1, 2, 3, 4, 5]
    assert items[0] == first
    assert (items[1]["agent"], items[1]["model"], items[1]["tokens_in"]) == ("diagnoser", "m", 5)
    page, total = await repo.list_trace(inc1, limit=2, offset=3)
    assert ([i["seq"] for i in page], total) == ([4, 5], 5)
    with pytest.raises(NotFoundError):
        await repo.list_trace(99)
    with pytest.raises(NotFoundError):
        await repo.add_trace(99, _step(1), at(0))
    with pytest.raises(ValueError, match="unknown trace agent"):
        await repo.add_trace(inc1, _step(1, agent="hacker"), at(0))


async def test_repo_trace_sink_persists_and_publishes(repo: IncidentRepo) -> None:
    inc = await _incident(repo)
    bus = EventBus()
    sub = bus.subscribe("agent.trace")
    sink = RepoTraceSink(repo, bus, clock=lambda: at(30))
    await sink.emit(inc, _step(1, agent="grounding", step="grounding"))
    event = sub.queue.get_nowait()
    assert event.data["incident_id"] == "INC-0001"
    assert event.data["seq"] == 1
    assert event.data["agent"] == "grounding"
    assert (await repo.list_trace(inc))[1] == 1

    # Unknown incident: storing fails, the sink logs, still publishes, never raises.
    await sink.emit(99, _step(2))
    event = sub.queue.get_nowait()
    assert (event.data["incident_id"], event.data["seq"]) == ("INC-0099", None)


async def test_repo_trace_sink_survives_a_broken_bus(repo: IncidentRepo) -> None:
    class BrokenBus(EventBus):
        def publish(self, type_: str, data: Any = None) -> Any:
            raise RuntimeError("boom")

    inc = await _incident(repo)
    await RepoTraceSink(repo, BrokenBus()).emit(inc, _step(1))
    assert (await repo.list_trace(inc))[1] == 1


# --- llm calls ---------------------------------------------------------------------------------


def _rec(incident_id: int | None, **kw: Any) -> LLMCallRecord:
    base = LLMCallRecord(
        agent="diagnoser",
        incident_id=incident_id,
        model="claude-x",
        prompt_version="diagnoser@1",
        input_tokens=1000,
        output_tokens=250,
        cost_usd=0.0125,
        latency_ms=812.0,
        ok=True,
    )
    return replace(base, **kw)


async def _llm_rows(repo: IncidentRepo) -> list[LLMCall]:
    async with repo._sm() as session:
        return list(await session.scalars(select(LLMCall).order_by(LLMCall.id)))


async def test_record_llm_call_counts_tokens_and_cost(repo: IncidentRepo) -> None:
    inc = await _incident(repo)
    ts: datetime = at(40)
    await repo.record_llm_call(_rec(inc), ts)
    await repo.record_llm_call(_rec(inc, ok=False, error="timeout", output_tokens=0), ts)
    await repo.record_llm_call(_rec(None), ts)
    await repo.record_llm_call(_rec(99), ts)  # unknown incident: row kept, not linked

    summary = await repo.incident_summary(inc)
    assert summary.tokens_used == 2250
    assert summary.llm_cost_usd == pytest.approx(0.025)
    rows = await _llm_rows(repo)
    assert [r.incident_id for r in rows] == [inc, inc, None, None]
    assert (rows[1].ok, rows[1].error, rows[1].prompt_version) == (False, "timeout", "diagnoser@1")
    assert rows[0].created_at == ts
