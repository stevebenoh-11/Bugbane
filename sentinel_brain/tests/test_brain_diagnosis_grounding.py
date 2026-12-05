"""Grounding Verifier (BUILD_PLAN 8.5): claims, root service, category consistency."""

from __future__ import annotations

from typing import Any

import pytest

from sentinel_brain.investigation.grounding import (
    WITHHELD_EXPLANATION,
    evidence_numbers,
    normalize_ref,
    value_matches,
    verify_hypothesis,
)
from sentinel_brain.investigation.model import EvidenceItem, EvidenceKind, Inventory
from sentinel_brain.llm.schemas import Claim, Hypothesis
from sentinel_brain.tests.diagnosis_support import T0

INVENTORY = Inventory(
    services=frozenset({"gateway", "orders", "payments", "inventory"}),
    containers=frozenset({"sentinel-payments-1", "sentinel-orders-1"}),
    versions=frozenset({"v1", "v2", "payments:v1", "payments:v2"}),
)
CATALOG = frozenset({"gateway", "orders", "payments", "inventory", "shop-db", "redis"})


def _ev(n: int, kind: EvidenceKind, payload: dict[str, Any]) -> EvidenceItem:
    return EvidenceItem(
        id=n, kind=kind, source="test", summary=f"evidence {n}", payload=payload, captured_at=T0
    )


EVIDENCE = {
    e.ref: e
    for e in (
        _ev(1, "metric", {"signal": "mem_mb", "values": {"mem_mb": 171.0, "slope_mb_s": 0.5}}),
        _ev(2, "deploy", {"entities": ["payments", "payments:v2"], "version": "v2"}),
        _ev(3, "event", {"action": "oom", "exit_code": 137, "entities": ["nginx-sidecar"]}),
        _ev(4, "metric", {"series": [[1764929730, 80.0], [1764929910, 0.0]]}),
        _ev(5, "log", {"templates": ["ERROR payment declined <*>"], "count": 12}),
    )
}


def _hyp(
    claims: list[Claim],
    *,
    root: str = "payments",
    category: Any = "dependency_failure",
    evidence_ids: list[str] | None = None,
    explanation: str = "payments fails.",
) -> Hypothesis:
    return Hypothesis(
        root_service=root,
        category=category,
        explanation=explanation,
        evidence_ids=evidence_ids or ["EV-0001", "EV-0002"],
        claims=claims,
        llm_confidence=0.9,
    )


def _verify(h: Hypothesis) -> Any:
    return verify_hypothesis(h, EVIDENCE, INVENTORY, CATALOG)


def test_invented_image_tag_is_rejected_and_removed_from_explanation() -> None:
    h = _hyp(
        [
            Claim(text="payments v2 deployed", evidence_id="EV-0002", entity="payments:v2"),
            Claim(text="nginx:1.99 rolled out", evidence_id="EV-0002", entity="nginx:1.99"),
        ],
        category="bad_deployment",
        explanation=(
            "payments:v2 was deployed 2 minutes ago. The nginx:1.99 sidecar crashed. "
            "Errors started right after."
        ),
    )
    r = _verify(h)
    assert [c.verified for c in r.claims] == [True, False]
    assert r.claims[1].reason == "entity not in inventory"
    assert r.grounding_score == 0.5
    assert "entity nginx:1.99 not in inventory" in r.reasons
    assert r.displayed_explanation == (
        "payments:v2 was deployed 2 minutes ago. Errors started right after."
    )
    assert r.category_consistent and r.root_known


def test_entity_listed_in_cited_evidence_is_accepted() -> None:
    r = _verify(_hyp([Claim(text="sidecar oom", evidence_id="EV-0003", entity="nginx-sidecar")]))
    assert r.claims[0].verified
    # ... but only for the evidence that names it.
    r = _verify(_hyp([Claim(text="sidecar", evidence_id="EV-0001", entity="nginx-sidecar")]))
    assert not r.claims[0].verified


def test_unknown_root_service_is_reported() -> None:
    r = _verify(_hyp([Claim(text="x", evidence_id="EV-0001")], root="billing"))
    assert r.root_known is False
    assert "root service billing not in catalog" in r.reasons


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        (0.5, True),
        (0.57, True),
        (0.43, True),
        (0.6, False),
        (0.4, False),
        (171, True),
        (200, False),
    ],
)
def test_value_within_15_percent(value: float, ok: bool) -> None:
    r = _verify(_hyp([Claim(text="grows", evidence_id="EV-0001", entity="orders", value=value)]))
    assert r.claims[0].verified is ok
    if not ok:
        assert r.claims[0].reason is not None
        assert r.claims[0].reason.startswith("value not supported by evidence (cited")
        assert "171" in r.claims[0].reason


def test_value_failure_removes_only_the_sentence_with_that_number() -> None:
    h = _hyp(
        [
            Claim(text="mem 171 MB", evidence_id="EV-0001", entity="orders", value=171.0),
            Claim(text="grows 0.9 MB/s", evidence_id="EV-0001", entity="orders", value=0.9),
        ],
        explanation="orders memory is at 171 MB. orders grows 0.9 MB/s.",
    )
    r = _verify(h)
    assert r.displayed_explanation == "orders memory is at 171 MB."


def test_series_pairs_and_zero_values() -> None:
    assert evidence_numbers(EVIDENCE["EV-0004"].payload) == [80.0, 0.0]
    assert _verify(_hyp([Claim(text="80", evidence_id="EV-0004", value=80)])).claims[0].verified
    assert _verify(_hyp([Claim(text="0", evidence_id="EV-0004", value=0)])).claims[0].verified
    assert value_matches(0.0, 0.0) and not value_matches(0.001, 0.0)
    # Top-level numbers count too; the timestamps' pair partner does not.
    assert _verify(_hyp([Claim(text="12", evidence_id="EV-0005", value=12)])).claims[0].verified


def test_unknown_evidence_id_fails_the_claim() -> None:
    h = _hyp(
        [
            Claim(text="ok", evidence_id="EV-0001", entity="orders"),
            Claim(text="made up", evidence_id="EV-0099", entity="orders"),
        ],
        evidence_ids=["EV-0001", "EV-0099"],
    )
    r = _verify(h)
    assert [c.verified for c in r.claims] == [True, False]
    assert r.claims[1].reason == "unknown evidence id"
    assert r.valid_evidence_ids == ("EV-0001",)
    assert "unknown evidence id EV-0099" in r.reasons


def test_evidence_ids_are_normalized() -> None:
    assert normalize_ref("ev-31") == "EV-0031"
    assert normalize_ref("31") == "EV-0031"
    assert normalize_ref("EV-0000") is None
    assert normalize_ref("HYP-0001") is None
    r = _verify(_hyp([Claim(text="x", evidence_id="ev-1")], evidence_ids=["EV-1", "EV-0002"]))
    assert r.claims[0].verified and r.claims[0].evidence_id == "EV-0001"
    assert r.valid_evidence_ids == ("EV-0001", "EV-0002")


@pytest.mark.parametrize(
    ("category", "refs", "consistent"),
    [
        ("bad_deployment", ["EV-0001", "EV-0005"], False),
        ("bad_deployment", ["EV-0001", "EV-0002"], True),
        ("crash", ["EV-0001", "EV-0005"], False),
        ("crash", ["EV-0003", "EV-0005"], True),
        ("resource_exhaustion", ["EV-0005", "EV-0002"], False),
        ("resource_exhaustion", ["EV-0005", "EV-0003"], True),
        ("traffic_surge", ["EV-0005", "EV-0002"], True),
    ],
)
def test_category_consistency(category: str, refs: list[str], consistent: bool) -> None:
    claims = [Claim(text="x", evidence_id=refs[0])]
    r = _verify(_hyp(claims, category=category, evidence_ids=refs))
    assert r.category_consistent is consistent


def test_no_claims_scores_zero_and_all_failed_withholds_explanation() -> None:
    assert _verify(_hyp([])).grounding_score == 0.0
    r = _verify(
        _hyp(
            [Claim(text="x", evidence_id="EV-0002", entity="payments:v9")],
            explanation="payments:v9 broke it.",
        )
    )
    assert r.grounding_score == 0.0
    assert r.displayed_explanation == WITHHELD_EXPLANATION
