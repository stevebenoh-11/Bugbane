"""KB fingerprints and similarity (BUILD_PLAN 8.8), incl. a real diagnosed S5 incident."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sentinel_brain.bus import EventBus
from sentinel_brain.db.incident_repo import AnomalyOut, IncidentDetail
from sentinel_brain.kb.fingerprint import (
    WEIGHTS,
    build_fingerprint,
    fingerprint_from_detail,
    fingerprint_from_json,
    jaccard,
    normalize_signal,
    similarity,
    template_ref,
)
from sentinel_brain.kb.model import MATCH_THRESHOLD, Fingerprint
from sentinel_brain.settings import BrainSettings
from sentinel_brain.tests.incidents_support import migrated_repo
from sentinel_brain.tests.test_brain_investigation_agent import _s5_incident
from sentinel_brain.tests.test_brain_monitor import World


def fp(
    root: str = "orders",
    category: str = "resource_exhaustion",
    signals: tuple[str, ...] = ("mem_mb", "p95_ms"),
    templates: tuple[str, ...] = ("T12",),
    deploy: bool = False,
) -> Fingerprint:
    return build_fingerprint(root, category, signals, templates, deploy)


def anomaly(signal: str, service: str = "orders", n: int = 1) -> AnomalyOut:
    return AnomalyOut(
        id=f"AN-{n:04d}",
        service=service,
        signal=signal,
        detector="ewma",
        kind="observed",
        value=1.0,
        baseline=None,
        threshold=None,
        score=0.9,
        severity="critical",
        eta_s=None,
        explanation="x",
        started_at="2026-12-05T10:15:30Z",
        ended_at=None,
        incident_id="INC-0001",
    )


def detail(**overrides: Any) -> IncidentDetail:
    base: dict[str, Any] = {
        "id": "INC-0001",
        "title": "orders memory leak",
        "state": "DIAGNOSED",
        "severity": "critical",
        "priority_score": 80.0,
        "priority_breakdown": {},
        "root_service": "orders",
        "category": "resource_exhaustion",
        "confidence": 0.8,
        "affected_services": ["orders"],
        "opened_at": "2026-12-05T10:15:31Z",
        "resolved_at": None,
        "mttd_s": 42.0,
        "mttr_s": None,
        "degraded_mode": False,
        "security_flag": False,
        "attempts": 0,
        "tokens_used": 0,
        "llm_cost_usd": 0.0,
        "timeline": [],
        "root_candidates": [],
        "anomalies": [],
    }
    base.update(overrides)
    return IncidentDetail(**base)


# --- pure helpers ------------------------------------------------------------------------------


def test_weights_sum_to_one() -> None:
    assert sum(WEIGHTS.values()) == pytest.approx(1.0)


def test_normalization() -> None:
    assert normalize_signal("log:9") == "log"
    assert normalize_signal("log") == "log"
    assert normalize_signal("log_rate") == "log_rate"
    assert normalize_signal("p95_ms") == "p95_ms"
    assert template_ref(9) == "T9"
    assert template_ref("T09") == "T9"
    assert template_ref("log:12") == "T12"
    assert template_ref("abc") is None
    assert template_ref(True) is None
    f = build_fingerprint(None, "", ["log:9", "log:3", "mem_mb"], [9, "T3", 9, "7", 1], False)
    assert f.root_service == "unknown" and f.category == "unknown"
    assert f.signals == frozenset({"log", "mem_mb"})
    assert f.log_templates == frozenset({"T9", "T3", "T7"})  # first 3 distinct, in order


def test_json_round_trip_ignores_extra_keys() -> None:
    a = fp(deploy=True)
    data = {**a.as_json(), "feedback": {"ratings": {"1": "up"}}}
    assert fingerprint_from_json(data) == a
    assert fingerprint_from_json({}) == build_fingerprint(None, None, [], [], False)


def test_jaccard() -> None:
    assert jaccard(frozenset(), frozenset()) == 1.0
    assert jaccard(frozenset({"a"}), frozenset()) == 0.0
    assert jaccard(frozenset({"a", "b"}), frozenset({"b", "c"})) == pytest.approx(1 / 3)


def test_identical_is_one_and_symmetric() -> None:
    a = fp()
    assert similarity(a, fp()) == 1.0
    b = fp(signals=("p95_ms", "error_rate"), templates=("T1", "T12"), deploy=True)
    assert similarity(a, b) == similarity(b, a)
    assert 0.0 <= similarity(a, b) <= 1.0


def test_unrelated_is_below_threshold() -> None:
    a = fp()
    b = fp("payments", "bad_deployment", ("error_rate",), ("T3",), True)
    assert similarity(a, b) == 0.0
    # Same signals but another service or another category never match.
    assert similarity(a, fp(root="inventory")) == pytest.approx(0.70)
    assert similarity(a, fp(category="crash")) == pytest.approx(0.70)
    assert similarity(a, fp(root="inventory")) < MATCH_THRESHOLD


def test_same_service_and_category_with_other_signals() -> None:
    a = fp(signals=("mem_mb",), templates=())
    # Disjoint signals, both without templates, same deploy flag: 0.3+0.3+0+0.1+0.05 = 0.75.
    assert similarity(a, fp(signals=("cpu_pct",), templates=())) == pytest.approx(0.75)
    # Disjoint signals and disjoint templates: 0.65, no match.
    b = fp(signals=("mem_mb",), templates=("T1",))
    c = fp(signals=("cpu_pct",), templates=("T2",))
    assert similarity(b, c) == pytest.approx(0.65)
    # Partly overlapping signals stay a match.
    d = fp(signals=("mem_mb", "p95_ms", "error_rate"))
    assert similarity(fp(), d) >= MATCH_THRESHOLD


# --- from an incident detail -------------------------------------------------------------------


def test_fingerprint_from_synthetic_detail() -> None:
    d = detail(
        anomalies=[anomaly("log:9", n=1), anomaly("mem_mb", n=2), anomaly("p95_ms", "gateway", 3)],
        evidence=[
            {
                "id": "EV-0002",
                "kind": "log",
                "source": "logs:gateway",
                "summary": "...",
                "payload": {"templates": [{"template_id": 99}]},
                "quarantined": False,
            },
            {
                "id": "EV-0003",
                "kind": "log",
                "source": "logs:orders",
                "summary": "...",
                "payload": {"templates": [{"template_id": 9}, {"template_id": 12}]},
                "quarantined": True,
            },
        ],
        hypotheses=[
            {"rank": 1, "root_service": "payments", "category": "crash", "status": "rejected"},
            {
                "rank": 2,
                "root_service": "orders",
                "category": "resource_exhaustion",
                "status": "accepted",
            },
        ],
    )
    f = fingerprint_from_detail(d)
    assert f.root_service == "orders"
    assert f.category == "resource_exhaustion"
    assert f.signals == frozenset({"log", "mem_mb", "p95_ms"})
    # log anomaly first, then the root service's log evidence, then the rest: T9, T12, T99.
    assert f.log_templates == frozenset({"T9", "T12", "T99"})
    assert f.had_recent_deploy is False


def test_deploy_flag_and_incident_fallback() -> None:
    deploy_ev = {
        "id": "EV-0001",
        "kind": "deploy",
        "source": "changes:deploy",
        "summary": "",
        "payload": {"change": "deploy", "service": "payments"},
        "quarantined": False,
    }
    d = detail(evidence=[deploy_ev], root_service="payments", category="dependency_failure")
    f = fingerprint_from_detail(d)
    assert f.root_service == "payments" and f.category == "dependency_failure"
    assert f.had_recent_deploy is True
    # Another service's deploy is not this incident's deploy (live S1 regression).
    other = {**deploy_ev, "payload": {"change": "deploy"}, "summary": "payments was deployed v1"}
    d2 = detail(evidence=[other], root_service="orders", category="resource_exhaustion")
    assert fingerprint_from_detail(d2).had_recent_deploy is False
    assert fingerprint_from_detail(detail(category="bad_deployment")).had_recent_deploy is True
    blank = fingerprint_from_detail(detail(root_service=None, category=None))
    assert (blank.root_service, blank.category, blank.signals) == (
        "unknown",
        "unknown",
        frozenset(),
    )


async def test_fingerprint_from_real_s5_incident(tmp_path: Path) -> None:
    world = World()
    bus = EventBus(clock=lambda: world.now)
    settings = BrainSettings.from_env({"LLM_PROVIDER": "none"})
    async with migrated_repo(tmp_path) as repo:
        incident_id, agent = await _s5_incident(repo, world, bus, settings, via_hook=False)
        await agent.stop()
        d = await repo.incident_detail(incident_id)
    f = fingerprint_from_detail(d)
    assert f.root_service == "inventory"
    assert f.category == "dependency_failure"
    assert "p95_ms" in f.signals
    assert not any(s.startswith("log:") for s in f.signals)
    assert len(f.log_templates) <= 3
    assert f.had_recent_deploy is False
    assert similarity(f, fingerprint_from_detail(d)) == 1.0
    assert fingerprint_from_json(f.as_json()) == f
