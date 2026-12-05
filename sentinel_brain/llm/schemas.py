"""RCA output schema (BUILD_PLAN 8.5): what the Diagnoser asks the LLM for.

The pydantic models are the source of truth. Providers send `rca_json_schema()` to the model as a
structured-output schema; the Diagnoser validates the returned text with
`RCAResult.model_validate_json` (one repair retry on failure, then the deterministic fallback).

Evidence IDs are the API form (`EV-0031`); the Grounding Verifier checks every one of them.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from sentinel_brain.correlation.model import Category

RcaStatus = Literal["CONCLUSIVE", "INCONCLUSIVE"]
HypothesisStatus = Literal["accepted", "rejected", "ungrounded"]

EXPLANATION_MAX = 600
SUMMARY_MAX = 800
CLAIM_TEXT_MAX = 300
MAX_HYPOTHESES = 3
MIN_EVIDENCE_PER_HYPOTHESIS = 2


class Claim(BaseModel):
    """One atomic factual statement, tied to the evidence item that proves it."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(max_length=CLAIM_TEXT_MAX)
    evidence_id: str
    # A service, container, or image/version tag (`payments:v2`) named by the claim; checked
    # against the live inventory so invented tags are caught.
    entity: str | None = None
    # A number the claim states (`0.5` for "grows 0.5 MB/s"); checked within ±15 % of the evidence.
    value: float | None = None


class Hypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root_service: str
    category: Category
    explanation: str = Field(max_length=EXPLANATION_MAX)
    evidence_ids: list[str] = Field(min_length=MIN_EVIDENCE_PER_HYPOTHESIS)
    claims: list[Claim]
    llm_confidence: float = Field(ge=0.0, le=1.0)


class RCAResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: RcaStatus
    summary: str = Field(max_length=SUMMARY_MAX)
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=MAX_HYPOTHESES)
    missing_information: list[str] = Field(default_factory=list)


def rca_json_schema() -> dict[str, Any]:
    """JSON schema of `RCAResult` for structured outputs (constraints enforced again by pydantic).

    Providers may need to post-process it (see `llm.jsonschema.strict_schema`).
    """
    return RCAResult.model_json_schema()
