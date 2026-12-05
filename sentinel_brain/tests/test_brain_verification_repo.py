"""Phase 6 verification persistence on SQLite: pending -> finished, list by incident, API shape."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel_brain.db.remediation_repo import RemediationRepo
from sentinel_brain.db.verification_repo import VerificationRepo, verification_out
from sentinel_brain.tests.remediation_support import add_incident, at, migrated_sessionmaker
from sentinel_brain.verification.criteria import criteria_json
from sentinel_brain.verification.model import (
    Criterion,
    CriterionResult,
    VerificationResult,
    VerificationStore,
)

P95 = Criterion("orders", "p95_ms", "<=", 99.6, "orders p95 ≤ 1.2\u00d7 baseline (99.6 ms)")
HEALTH = Criterion("orders", "health", "==", "healthy", "orders healthy")


async def action(sm: async_sessionmaker[AsyncSession], incident_id: int, key: str) -> int:
    row = await RemediationRepo(sm).create_action(
        incident_id=incident_id,
        plan_id=None,
        action_id="restart_service",
        params={"service": "orders"},
        risk_tier="T1",
        origin="planner",
        idempotency_key=key,
        state="succeeded",
        ts=at(0),
    )
    return row.id


def result() -> VerificationResult:
    return VerificationResult(
        outcome="success",
        criteria=(CriterionResult(P95, 84.2, True), CriterionResult(HEALTH, "healthy", True)),
        samples={"orders.p95_ms": [("2026-12-05T10:00:45Z", 86.0)]},
        started_at=at(40),
        finished_at=at(100),
        reason="all 2 criteria passed over 60 s",
    )


async def test_pending_then_finished_round_trip(tmp_path: Path) -> None:
    async with migrated_sessionmaker(tmp_path) as sm:
        inc = await add_incident(sm)
        act = await action(sm, inc, "INC-1:0")
        repo = VerificationRepo(sm)
        pre = {"ts": "2026-12-05T10:00:40Z", "orders.p95_ms": 140.0, "orders.health": "healthy"}
        row = await repo.start_verification(act, 60, criteria_json([P95, HEALTH]), pre, at(40))
        assert row.outcome is None
        assert row.finished_at is None
        assert row.action_pk == act
        assert row.started_at == at(40)
        assert row.pre_action == pre

        pending = verification_out(row)
        assert pending["outcome"] == "pending"
        assert pending["finished_at"] is None
        assert pending["criteria"][0] == {
            "label": "orders p95 ≤ 1.2\u00d7 baseline (99.6 ms)",
            "target": 99.6,
            "observed": None,
            "passed": None,
        }

        progress = {
            "outcome": "pending",
            "criteria": [
                {
                    "label": "orders healthy",
                    "target": "healthy",
                    "observed": "healthy",
                    "passed": True,
                }
            ],
            "samples": {"orders.p95_ms": [["2026-12-05T10:00:45Z", 90.0]]},
            "elapsed_s": 5.0,
        }
        live = verification_out(row, progress)
        assert live["outcome"] == "pending"
        assert live["elapsed_s"] == 5.0
        assert live["criteria"][0]["passed"] is True
        assert live["samples"] == {"orders.p95_ms": [["2026-12-05T10:00:45Z", 90.0]]}

        done = await repo.finish_verification(row.id, result())
        assert done.outcome == "success"
        assert done.finished_at == at(100)
        fetched = await repo.get_verification(row.id)
        assert fetched == done

        out = verification_out(done, progress)  # progress is ignored once finished
        assert out == {
            "id": f"VER-{row.id:04d}",
            "action_id": f"ACT-{act:04d}",
            "window_s": 60,
            "started_at": "2026-12-05T10:00:40Z",
            "finished_at": "2026-12-05T10:01:40Z",
            "criteria": [
                {
                    "label": "orders p95 ≤ 1.2\u00d7 baseline (99.6 ms)",
                    "target": 99.6,
                    "observed": 84.2,
                    "passed": True,
                },
                {
                    "label": "orders healthy",
                    "target": "healthy",
                    "observed": "healthy",
                    "passed": True,
                },
            ],
            "samples": {"orders.p95_ms": [["2026-12-05T10:00:45Z", 86.0]]},
            "pre_action": pre,
            "outcome": "success",
        }


async def test_list_by_incident(tmp_path: Path) -> None:
    async with migrated_sessionmaker(tmp_path) as sm:
        inc_a = await add_incident(sm, "a")
        inc_b = await add_incident(sm, "b")
        act_a1 = await action(sm, inc_a, "A:0")
        act_a2 = await action(sm, inc_a, "A:1")
        act_b = await action(sm, inc_b, "B:0")
        repo = VerificationRepo(sm)
        v1 = await repo.start_verification(act_a1, 60, [], {}, at(10))
        vb = await repo.start_verification(act_b, 60, [], {}, at(20))
        v2 = await repo.start_verification(act_a2, 30, [], {}, at(30))
        await repo.finish_verification(v1.id, result())

        rows = await repo.list_verifications(inc_a)
        assert [r.id for r in rows] == [v1.id, v2.id]
        assert [r.outcome for r in rows] == ["success", None]
        assert [r.id for r in await repo.list_verifications(inc_b)] == [vb.id]
        assert await repo.list_verifications(999) == []


async def test_finish_unknown_verification(tmp_path: Path) -> None:
    async with migrated_sessionmaker(tmp_path) as sm:
        repo = VerificationRepo(sm)
        store: VerificationStore = repo  # contract conformance, checked by mypy
        with pytest.raises(LookupError):
            await store.finish_verification(42, result())
        assert await repo.get_verification(42) is None
