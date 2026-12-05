"""Final hypothesis confidence (BUILD_PLAN 8.5, DECISIONS D-003).

final = 0.35·llm + 0.25·grounding + 0.25·heuristic + 0.15·kb, renormalized over the terms that are
present: the LLM term is absent in the deterministic fallback (D-003), the KB term when there is no
knowledge-base entry.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Final

from sentinel_brain.correlation.model import RootCandidate

W_LLM: Final = 0.35
W_GROUNDING: Final = 0.25
W_HEURISTIC: Final = 0.25
W_KB: Final = 0.15
TOP_N: Final = 3


def _unit(x: float) -> float:
    return 0.0 if not math.isfinite(x) else max(0.0, min(1.0, x))


def confidence(llm: float | None, grounding: float, heuristic: float, kb: float | None) -> float:
    """Weighted mean of the present terms (each clamped to 0..1); result in 0..1."""
    terms = [(W_GROUNDING, grounding), (W_HEURISTIC, heuristic)]
    if llm is not None:
        terms.append((W_LLM, llm))
    if kb is not None:
        terms.append((W_KB, kb))
    total = math.fsum(w for w, _ in terms)
    return _unit(math.fsum(w * _unit(v) for w, v in terms) / total)


def heuristic_agreement(root_service: str, candidates: Sequence[RootCandidate]) -> float:
    """1.0 if `root_service` is the top deterministic candidate, 0.5 if in the top 3, else 0."""
    ranked = sorted(candidates, key=lambda c: (c.rank, -c.score))
    names = [c.service for c in ranked[:TOP_N]]
    if names and names[0] == root_service:
        return 1.0
    return 0.5 if root_service in names else 0.0
