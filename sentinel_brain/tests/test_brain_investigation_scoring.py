"""Confidence formula and heuristic agreement (BUILD_PLAN 8.5, D-003)."""

from __future__ import annotations

import pytest

from sentinel_brain.correlation.model import RootCandidate
from sentinel_brain.investigation.scoring import confidence, heuristic_agreement


@pytest.mark.parametrize(
    ("llm", "grounding", "heuristic", "kb", "expected"),
    [
        (0.8, 1.0, 1.0, 0.5, 0.35 * 0.8 + 0.25 + 0.25 + 0.15 * 0.5),  # all terms: weights sum to 1
        (0.8, 1.0, 1.0, None, (0.35 * 0.8 + 0.5) / 0.85),  # no KB entry: renormalized
        (None, 1.0, 1.0, None, 1.0),  # fallback (D-003): grounding + heuristic only
        (None, 1.0, 0.5, None, 0.75),
        (None, 1.0, 0.0, None, 0.5),
        (None, 1.0, 0.0, 0.0, 0.25 / 0.65),
        (None, 1.0, 1.0, 1.0, 1.0),
        (0.9, 0.5, 0.0, None, (0.35 * 0.9 + 0.125) / 0.85),
    ],
)
def test_confidence_renormalizes_over_present_terms(
    llm: float | None, grounding: float, heuristic: float, kb: float | None, expected: float
) -> None:
    assert confidence(llm, grounding, heuristic, kb) == pytest.approx(expected)


def test_confidence_clamps_inputs() -> None:
    assert confidence(1.7, 2.0, 1.0, None) == pytest.approx(1.0)
    assert confidence(-1.0, -1.0, 0.0, None) == 0.0
    assert confidence(float("nan"), 1.0, 1.0, None) == pytest.approx(0.5 / 0.85)


CANDIDATES = (
    RootCandidate("orders", 2, 0.5, ()),
    RootCandidate("inventory", 1, 0.9, ()),
    RootCandidate("gateway", 3, 0.3, ()),
    RootCandidate("payments", 4, 0.1, ()),
)


@pytest.mark.parametrize(
    ("root", "expected"),
    [("inventory", 1.0), ("orders", 0.5), ("gateway", 0.5), ("payments", 0.0), ("redis", 0.0)],
)
def test_heuristic_agreement_by_rank(root: str, expected: float) -> None:
    assert heuristic_agreement(root, CANDIDATES) == expected


def test_heuristic_agreement_without_candidates() -> None:
    assert heuristic_agreement("inventory", ()) == 0.0
