"""KBRepo (BUILD_PLAN 8.8) on a migrated SQLite database: outcomes, matching, feedback, paging."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from sentinel_brain.bus import EventBus
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.db.migrate import upgrade_to_head
from sentinel_brain.db.session import create_engine, make_sessionmaker
from sentinel_brain.kb.fingerprint import build_fingerprint, fingerprint_from_detail
from sentinel_brain.kb.model import Fingerprint, KBEntryOut, KBMatch, KnowledgeBase
from sentinel_brain.kb.repo import KBRepo, kb_entry_out, kb_match_label, kb_match_out
from sentinel_brain.settings import BrainSettings
from sentinel_brain.tests.incidents_support import assessment, at, sqlite_url
from sentinel_brain.tests.test_brain_investigation_agent import _s5_incident
from sentinel_brain.tests.test_brain_monitor import World


@asynccontextmanager
async def kb_db(tmp_path: Path) -> AsyncIterator[tuple[IncidentRepo, KBRepo]]:
    url = sqlite_url(tmp_path)
    await asyncio.to_thread(upgrade_to_head, url)
    engine = create_engine(url)
    try:
        sm = make_sessionmaker(engine)
        yield IncidentRepo(sm), KBRepo(sm)
    finally:
        await engine.dispose()


async def new_incident(repo: IncidentRepo) -> int:
    return (await repo.create_incident(assessment(), [], at(0), None)).id


def fp(
    root: str = "orders",
    category: str = "resource_exhaustion",
    signals: tuple[str, ...] = ("mem_mb", "p95_ms"),
    templates: tuple[str, ...] = ("T12",),
) -> Fingerprint:
    return build_fingerprint(root, category, signals, templates, False)


def test_kbrepo_satisfies_protocol() -> None:
    def accepts(kb: KnowledgeBase) -> KnowledgeBase:
        return kb

    assert accepts(KBRepo(make_sessionmaker(create_engine("sqlite+aiosqlite://")))) is not None


async def test_outcomes_accumulate_on_one_entry(tmp_path: Path) -> None:
    async with kb_db(tmp_path) as (incidents, kb):
        ids = [await new_incident(incidents) for _ in range(3)]
        e1 = await kb.record_outcome(fp(), ids[0], "restart_service", True, at(10))
        e2 = await kb.record_outcome(fp(), ids[1], "restart_service", True, at(20))
        # Slightly different fingerprint (still >= 0.75) for the failure: same entry.
        near = fp(signals=("mem_mb", "p95_ms", "error_rate"))
        e3 = await kb.record_outcome(near, ids[2], "restart_service", False, at(30))
        assert e1.id == e2.id == e3.id
        assert (e3.success_count, e3.failure_count) == (2, 1)
        assert e3.success_rate == pytest.approx(2 / 3)
        assert e3.last_incident_id == ids[2]
        assert e3.updated_at == at(30)
        assert e3.fingerprint == fp()  # the stored fingerprint is kept
        items, total = await kb.list()
        assert total == 1 and items[0] == e3


async def test_other_action_or_failure_mode_creates_new_entry(tmp_path: Path) -> None:
    async with kb_db(tmp_path) as (incidents, kb):
        i1, i2, i3 = [await new_incident(incidents) for _ in range(3)]
        a = await kb.record_outcome(fp(), i1, "restart_service", True, at(1))
        b = await kb.record_outcome(fp(), i2, "increase_memory_limit", True, at(2))
        c = await kb.record_outcome(
            fp("payments", "bad_deployment"), i3, "restart_service", False, at(3)
        )
        assert len({a.id, b.id, c.id}) == 3
        _, total = await kb.list()
        assert total == 3


async def test_best_match(tmp_path: Path) -> None:
    async with kb_db(tmp_path) as (incidents, kb):
        assert await kb.best_match(fp()) is None  # empty KB
        i1 = await new_incident(incidents)
        entry = await kb.record_outcome(fp(), i1, "restart_service", True, at(1))
        m = await kb.best_match(fp())
        assert m is not None
        assert m.entry.id == entry.id and m.similarity == 1.0
        assert await kb.best_match(fp("payments", "bad_deployment", ("error_rate",), ())) is None
        assert await kb.best_match(fp(root="inventory")) is None  # 0.70 < 0.75
        # An incident whose own outcome is recorded does not match itself.
        assert await kb.best_match(fp(), exclude_incident_id=i1) is None
        assert await kb.best_match(fp(), exclude_incident_id=i1 + 1) is not None


async def test_best_match_ties_prefer_success_rate_then_recency(tmp_path: Path) -> None:
    async with kb_db(tmp_path) as (incidents, kb):
        i1, i2, i3 = [await new_incident(incidents) for _ in range(3)]
        await kb.record_outcome(fp(), i1, "restart_service", False, at(1))
        good = await kb.record_outcome(fp(), i2, "increase_memory_limit", True, at(2))
        m = await kb.best_match(fp())
        assert m is not None and m.entry.id == good.id
        # Same similarity and success rate: the most recently updated entry wins.
        newer = await kb.record_outcome(fp(), i3, "scale_out", True, at(3))
        m = await kb.best_match(fp())
        assert m is not None and m.entry.id == newer.id


async def test_feedback_is_idempotent_per_incident(tmp_path: Path) -> None:
    async with kb_db(tmp_path) as (incidents, kb):
        i1, i2, other = [await new_incident(incidents) for _ in range(3)]
        await kb.record_outcome(fp(), i1, "restart_service", True, at(1))
        await kb.record_feedback(i1, "up", at(2))
        await kb.record_feedback(i1, "up", at(3))
        (e,), _ = await kb.list()
        assert (e.feedback_up, e.feedback_down) == (1, 0)
        await kb.record_feedback(i1, "down", at(4))  # replaces the first rating
        (e,), _ = await kb.list()
        assert (e.feedback_up, e.feedback_down) == (0, 1)
        # A later incident on the same entry adds its own rating; the earlier one stays editable.
        await kb.record_outcome(fp(), i2, "restart_service", True, at(5))
        await kb.record_feedback(i2, "up", at(6))
        await kb.record_feedback(i1, "up", at(7))
        (e,), _ = await kb.list()
        assert (e.feedback_up, e.feedback_down) == (2, 0)
        assert e.fingerprint == fp()
        await kb.record_feedback(other, "down", at(8))  # unrelated incident: no-op
        (e,), _ = await kb.list()
        assert (e.feedback_up, e.feedback_down) == (2, 0)
        out = kb_entry_out(e)
        assert out["feedback"] == {"up": 2, "down": 0}
        assert "feedback" not in out["fingerprint"]
        with pytest.raises(ValueError, match="rating"):
            await kb.record_feedback(i1, "meh", at(9))  # type: ignore[arg-type]


async def test_list_paging_newest_first(tmp_path: Path) -> None:
    async with kb_db(tmp_path) as (incidents, kb):
        services = ["orders", "payments", "inventory"]
        for n, svc in enumerate(services):
            inc = await new_incident(incidents)
            await kb.record_outcome(fp(root=svc), inc, "restart_service", True, at(n))
        page, total = await kb.list(limit=2, offset=0)
        assert total == 3
        assert [e.fingerprint.root_service for e in page] == ["inventory", "payments"]
        page, total = await kb.list(limit=2, offset=2)
        assert total == 3 and [e.fingerprint.root_service for e in page] == ["orders"]


def _entry(**kw: object) -> KBEntryOut:
    base: dict[str, object] = {
        "id": 2,
        "fingerprint": fp(),
        "resolution_action_id": "restart_service",
        "success_count": 3,
        "failure_count": 0,
        "last_incident_id": 1,
        "feedback_up": 2,
        "feedback_down": 0,
        "updated_at": at(0),
    }
    base.update(kw)
    return KBEntryOut(**base)  # type: ignore[arg-type]


def test_api_shapes() -> None:
    e = _entry()
    assert kb_entry_out(e) == {
        "id": "KB-0002",
        "fingerprint": {
            "root_service": "orders",
            "category": "resource_exhaustion",
            "signals": ["mem_mb", "p95_ms"],
            "log_templates": ["T12"],
            "had_recent_deploy": False,
        },
        "category": "resource_exhaustion",
        "root_service": "orders",
        "resolution_action_id": "restart_service",
        "success_count": 3,
        "failure_count": 0,
        "success_rate": 1.0,
        "last_incident_id": "INC-0001",
        "feedback": {"up": 2, "down": 0},
    }
    assert kb_entry_out(_entry(success_count=0, last_incident_id=None))["success_rate"] is None
    m = KBMatch(entry=e, similarity=0.91666)
    assert kb_match_out(m) == {
        "entry_id": "KB-0002",
        "similarity": 0.92,
        "incident_id": "INC-0001",
        "action_id": "restart_service",
        "resolution_action_id": "restart_service",
        "success_count": 3,
        "failure_count": 0,
        "label": "Seen before: INC-0001, resolved by restart_service (success 3/3)",
    }
    failed = KBMatch(entry=_entry(success_count=0, failure_count=2), similarity=0.8)
    assert kb_match_label(failed) == "Seen before: INC-0001, tried restart_service (success 0/2)"


async def test_second_identical_s5_incident_is_seen_before(tmp_path: Path) -> None:
    world = World()
    bus = EventBus(clock=lambda: world.now)
    settings = BrainSettings.from_env({"LLM_PROVIDER": "none"})
    async with kb_db(tmp_path) as (incidents, kb):
        incident_id, agent = await _s5_incident(incidents, world, bus, settings, via_hook=False)
        await agent.stop()
        first = fingerprint_from_detail(await incidents.incident_detail(incident_id))
        await kb.record_outcome(first, incident_id, "restart_service", True, world.now)
        # The second run of the same scenario yields the same fingerprint.
        m = await kb.best_match(first)
        assert m is not None and m.similarity == 1.0
        assert kb_match_out(m)["label"] == (
            f"Seen before: INC-{incident_id:04d}, resolved by restart_service (success 1/1)"
        )
        other = build_fingerprint("payments", "bad_deployment", ["error_rate"], [], True)
        assert await kb.best_match(other) is None
