"""Grounding Verifier (BUILD_PLAN 8.5): deterministic checks of one LLM hypothesis.

Per claim:
- the cited evidence id exists and belongs to this incident (is in the evidence mapping);
- `entity` (if set) is known to the live inventory or named in the cited evidence's
  `payload["entities"]` (catches invented image tags such as `nginx:1.99`);
- `value` (if set) is within ±15 % of a number in the cited evidence payload.

Per hypothesis: `root_service` is in the service catalog, and the category is consistent with
the kinds of evidence it cites (`bad_deployment` needs a deploy item, `crash` an event,
`resource_exhaustion` a metric or event). Failed claims are removed from the displayed
explanation (sentences naming the failed entity / value are dropped).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from sentinel_brain.investigation.model import (
    EvidenceItem,
    EvidenceKind,
    Inventory,
    VerifiedClaim,
    evidence_ref,
)
from sentinel_brain.llm.schemas import Claim, Hypothesis

VALUE_TOLERANCE: Final = 0.15
REASON_UNKNOWN_EVIDENCE: Final = "unknown evidence id"
REASON_UNKNOWN_ENTITY: Final = "entity not in inventory"
# Evidence kinds a category must cite at least one of; categories not listed are unconstrained.
CATEGORY_REQUIRES: Final[dict[str, frozenset[EvidenceKind]]] = {
    "bad_deployment": frozenset({"deploy"}),
    "crash": frozenset({"event"}),
    "resource_exhaustion": frozenset({"metric", "event"}),
}
WITHHELD_EXPLANATION: Final = (
    "Explanation withheld: none of its statements could be verified against the evidence."
)

_REF_RE: Final = re.compile(r"^(?:EV-?)?0*(\d{1,18})$", re.IGNORECASE)
_SENTENCE_RE: Final = re.compile(r"(?<=[.!?])\s+")
_MAX_LISTED_NUMBERS: Final = 5


@dataclass(frozen=True, slots=True)
class GroundingResult:
    claims: tuple[VerifiedClaim, ...]
    valid_evidence_ids: tuple[str, ...]  # hypothesis evidence ids that exist, normalized, unique
    grounding_score: float  # verified claims / total claims (0 claims -> 0.0)
    category_consistent: bool
    root_known: bool
    displayed_explanation: str
    reasons: tuple[str, ...]  # human-readable failures, e.g. "entity nginx:1.99 not in inventory"

    @property
    def verified_count(self) -> int:
        return sum(1 for c in self.claims if c.verified)


def normalize_ref(raw: str) -> str | None:
    """`"EV-0031"`, `"ev-31"`, `"31"` -> `"EV-0031"`; None when it is not an evidence id."""
    m = _REF_RE.fullmatch(raw.strip())
    if m is None or int(m.group(1)) == 0:
        return None
    return evidence_ref(int(m.group(1)))


def _is_number(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)


def _numbers_in(value: Any) -> list[float]:
    """Numbers of a payload field: a number, a {name: number} mapping, a list of numbers, or a
    list of `[ts, value]` pairs (only the value counts)."""
    if _is_number(value):
        return [float(value)]
    out: list[float] = []
    if isinstance(value, Mapping):
        for v in value.values():
            out.extend(_numbers_in(v))
    elif isinstance(value, list | tuple):
        for v in value:
            if _is_number(v):
                out.append(float(v))
            elif isinstance(v, list | tuple) and len(v) == 2 and _is_number(v[1]):
                out.append(float(v[1]))
            elif isinstance(v, Mapping):
                out.extend(_numbers_in(v))
    return out


def evidence_numbers(payload: Mapping[str, Any]) -> list[float]:
    """Every number a claim may cite from this payload, de-duplicated, in payload order."""
    seen: dict[float, None] = {}
    for key, value in payload.items():
        if key == "entities":
            continue
        for n in _numbers_in(value):
            seen.setdefault(n, None)
    return list(seen)


def value_matches(claimed: float, actual: float) -> bool:
    """|claimed - actual| <= 15 % of |actual|; exact match when actual is 0."""
    if actual == 0:
        return claimed == 0
    return abs(claimed - actual) <= VALUE_TOLERANCE * abs(actual) * (1 + 1e-9)


def _entities_of(item: EvidenceItem) -> frozenset[str]:
    raw = item.payload.get("entities")
    if not isinstance(raw, list | tuple):
        return frozenset()
    return frozenset(e.strip() for e in raw if isinstance(e, str))


def _fmt(n: float) -> str:
    return f"{n:g}"


def _check_claim(
    claim: Claim, evidence: Mapping[str, EvidenceItem], inventory: Inventory
) -> tuple[VerifiedClaim, str | None]:
    """The verified claim plus a detailed failure reason (None when verified)."""
    ref = normalize_ref(claim.evidence_id)
    item = evidence.get(ref) if ref is not None else None

    def result(reason: str | None, detail: str | None) -> tuple[VerifiedClaim, str | None]:
        verified = VerifiedClaim(
            text=claim.text,
            evidence_id=ref or claim.evidence_id,
            entity=claim.entity,
            value=claim.value,
            verified=reason is None,
            reason=reason,
        )
        return verified, detail

    if item is None:
        return result(REASON_UNKNOWN_EVIDENCE, f"unknown evidence id {claim.evidence_id}")
    entity = claim.entity.strip() if claim.entity else None
    if entity and not inventory.knows(entity) and entity not in _entities_of(item):
        return result(REASON_UNKNOWN_ENTITY, f"entity {entity} not in inventory")
    if claim.value is not None:
        numbers = evidence_numbers(item.payload)
        if not math.isfinite(claim.value) or not any(
            value_matches(claim.value, n) for n in numbers
        ):
            shown = ", ".join(_fmt(n) for n in numbers[:_MAX_LISTED_NUMBERS]) or "no numbers"
            if len(numbers) > _MAX_LISTED_NUMBERS:
                shown += ", ..."
            reason = (
                f"value not supported by evidence (cited {_fmt(claim.value)}, evidence has {shown})"
            )
            return result(reason, f"value {_fmt(claim.value)} not in {item.ref}")
    return result(None, None)


def _failure_marker(claim: VerifiedClaim, inventory: Inventory) -> re.Pattern[str] | None:
    """What to look for in the explanation to remove the statement of a failed claim."""
    if claim.reason == REASON_UNKNOWN_ENTITY and claim.entity:
        return re.compile(re.escape(claim.entity.strip()), re.IGNORECASE)
    if claim.value is not None and math.isfinite(claim.value):
        return re.compile(rf"(?<![\d.]){re.escape(_fmt(claim.value))}(?![\d])")
    if claim.entity and not inventory.knows(claim.entity):
        return re.compile(re.escape(claim.entity.strip()), re.IGNORECASE)
    return None


def displayed_explanation(
    explanation: str, claims: Iterable[VerifiedClaim], inventory: Inventory
) -> str:
    """The explanation without the sentences that state a failed claim."""
    markers = [
        m for c in claims if not c.verified if (m := _failure_marker(c, inventory)) is not None
    ]
    text = explanation.strip()
    if not markers:
        return text
    sentences = [s for s in _SENTENCE_RE.split(text) if s.strip()]
    kept = [s for s in sentences if not any(m.search(s) for m in markers)]
    return " ".join(kept) if kept else WITHHELD_EXPLANATION


def _cited_kinds(refs: Iterable[str], evidence: Mapping[str, EvidenceItem]) -> set[EvidenceKind]:
    return {evidence[r].kind for r in refs if r in evidence}


def verify_hypothesis(
    h: Hypothesis,
    evidence: Mapping[str, EvidenceItem],
    inventory: Inventory,
    catalog_services: frozenset[str],
) -> GroundingResult:
    """Check one hypothesis against this incident's evidence (keyed by `EV-xxxx` ref)."""
    reasons: list[str] = []
    valid: dict[str, None] = {}
    for raw in h.evidence_ids:
        ref = normalize_ref(raw)
        if ref is not None and ref in evidence:
            valid.setdefault(ref, None)
        else:
            reasons.append(f"unknown evidence id {raw}")

    claims: list[VerifiedClaim] = []
    for claim in h.claims:
        verified, detail = _check_claim(claim, evidence, inventory)
        claims.append(verified)
        if detail is not None:
            reasons.append(detail)
    score = sum(1 for c in claims if c.verified) / len(claims) if claims else 0.0
    if not claims:
        reasons.append("no claims to verify")

    root_known = h.root_service in catalog_services
    if not root_known:
        reasons.append(f"root service {h.root_service} not in catalog")

    required = CATEGORY_REQUIRES.get(h.category)
    cited = _cited_kinds([*valid, *(c.evidence_id for c in claims)], evidence)
    consistent = required is None or bool(required & cited)
    if not consistent:
        need = " or ".join(sorted(required or ()))
        reasons.append(f"{h.category} without {need} evidence")

    return GroundingResult(
        claims=tuple(claims),
        valid_evidence_ids=tuple(valid),
        grounding_score=score,
        category_consistent=consistent,
        root_known=root_known,
        displayed_explanation=displayed_explanation(h.explanation, claims, inventory),
        reasons=tuple(reasons),
    )


__all__ = [
    "CATEGORY_REQUIRES",
    "REASON_UNKNOWN_ENTITY",
    "REASON_UNKNOWN_EVIDENCE",
    "VALUE_TOLERANCE",
    "GroundingResult",
    "displayed_explanation",
    "evidence_numbers",
    "normalize_ref",
    "value_matches",
    "verify_hypothesis",
]
