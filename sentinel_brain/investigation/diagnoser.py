"""Diagnoser (BUILD_PLAN 8.5): LLM root-cause analysis, then deterministic grounding and scoring.

One `complete_json` call (tier `rca`) with the versioned `diagnoser` prompt. Invalid output gets
exactly one repair call (the model sees its own text plus the validation errors); a second failure
raises `LLMSchemaError`. Any other `LLMError` propagates: the orchestrator then runs the
deterministic fallback. Each hypothesis is checked by the Grounding Verifier and scored with
`scoring.confidence`; the result is a `Diagnosis` with `degraded_mode=False`.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Final

from pydantic import ValidationError

from sentinel_brain.investigation import scoring
from sentinel_brain.investigation.grounding import GroundingResult, verify_hypothesis
from sentinel_brain.investigation.model import (
    Diagnosis,
    EvidenceItem,
    HypothesisStatus,
    InvestigationContext,
    RcaStatus,
    ScoredHypothesis,
    TraceSink,
    TraceStep,
)
from sentinel_brain.investigation.sanitize import render_evidence, scrub_text
from sentinel_brain.llm.gateway import LLMGateway
from sentinel_brain.llm.prompts import Prompt, load_prompt
from sentinel_brain.llm.provider import LLMError, LLMSchemaError, LLMUsage, Message
from sentinel_brain.llm.schemas import RCAResult, rca_json_schema

log = logging.getLogger(__name__)

PROMPT_NAME: Final = "diagnoser"
GROUNDING_MIN: Final = 0.6
CONCLUSIVE_MIN: Final = 0.5
MAX_ERRORS_SHOWN: Final = 10
_FENCE_RE: Final = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


@dataclass
class _Usage:
    tokens: int = 0
    cost_usd: float = 0.0

    def add(self, usage: LLMUsage, cost: float) -> None:
        self.tokens += usage.input_tokens + usage.output_tokens
        self.cost_usd += cost


def _strip_fences(raw: str) -> str:
    text = raw.strip()
    m = _FENCE_RE.match(text)
    return m.group(1) if m else text


def parse_rca(raw: str) -> RCAResult:
    """Validate the model's text (tolerating a Markdown code fence). Raises ValidationError."""
    return RCAResult.model_validate_json(_strip_fences(raw))


def validation_errors(exc: ValidationError) -> list[str]:
    out: list[str] = []
    for err in exc.errors()[:MAX_ERRORS_SHOWN]:
        loc = ".".join(str(p) for p in err.get("loc", ())) or "(root)"
        out.append(f"{loc}: {err.get('msg', 'invalid')}")
    if exc.error_count() > MAX_ERRORS_SHOWN:
        out.append(f"... {exc.error_count() - MAX_ERRORS_SHOWN} more")
    return out


def candidate_line(ctx: InvestigationContext) -> str:
    """`CANDIDATE: <top root service> <category>` (the MockProvider keys on this line)."""
    a = ctx.assessment
    top = a.root_service or next(
        (c.service for c in sorted(a.root_candidates, key=lambda c: c.rank)), "unknown"
    )
    return f"CANDIDATE: {top} {a.category}"


def build_user_message(
    ctx: InvestigationContext,
    evidence: Sequence[EvidenceItem],
    notes: str,
    services: Sequence[str],
    render: Callable[[EvidenceItem], str] | None = None,
) -> str:
    render = render or render_evidence
    a = ctx.assessment
    lines = [
        f"Incident INC-{ctx.incident_id:04d}: {scrub_text(a.title, max_chars=200)}",
        f"Severity: {a.severity}. Deterministic category: {a.category}. "
        f"Affected services: {', '.join(a.affected_services) or 'none'}.",
        f"Time now: {ctx.now.isoformat()}",
        "",
        f"Services (root_service must be one of these): {', '.join(services)}",
        "",
        "Deterministic root candidates (rank, score, reasons):",
    ]
    for c in sorted(a.root_candidates, key=lambda c: c.rank):
        reasons = "; ".join(scrub_text(r) for r in c.reasons)
        lines.append(f"  {c.rank}. {c.service} ({c.score:.2f}): {reasons or '-'}")
    if not a.root_candidates:
        lines.append("  (none)")
    lines += [candidate_line(ctx), "", "Investigator notes:", notes.strip() or "(none)", ""]
    lines.append(f"Evidence ({len(evidence)} items; cite them by id):")
    lines += [render(item) for item in evidence]
    return "\n".join(lines)


def repair_message(errors: Sequence[str]) -> str:
    listed = "\n".join(f"- {e}" for e in errors)
    return (
        "Your previous output is not valid for the required JSON schema:\n"
        f"{listed}\n"
        "Reply with the corrected JSON object only: no prose, no Markdown, no code fences."
    )


def _status(g: GroundingResult) -> HypothesisStatus:
    if not g.root_known or not g.category_consistent:
        return "rejected"
    if g.grounding_score < GROUNDING_MIN:
        return "ungrounded"
    return "accepted"


def _grounding_summary(h: ScoredHypothesis, g: GroundingResult) -> str:
    parts = [f"{g.verified_count}/{len(g.claims)} claims verified"]
    parts += [f"✗ {r}" for r in g.reasons]
    parts.append(f"{h.status}, confidence {h.final_confidence:.2f}")
    return "; ".join(parts)


class Diagnoser:
    def __init__(
        self,
        gateway: LLMGateway,
        trace: TraceSink,
        *,
        max_tokens: int = 4096,
        timeout_s: float = 60.0,
        catalog_services: frozenset[str] | None = None,
    ) -> None:
        self._gateway = gateway
        self._trace = trace
        self._max_tokens = max_tokens
        self._timeout_s = timeout_s
        self._catalog = catalog_services

    async def diagnose(
        self,
        ctx: InvestigationContext,
        evidence: Sequence[EvidenceItem],
        notes: str,
        *,
        kb_match: float | None = None,
    ) -> Diagnosis:
        prompt = load_prompt(PROMPT_NAME)
        services = self._catalog if self._catalog is not None else ctx.inventory.services
        first = Message(
            role="user",
            text=build_user_message(ctx, evidence, notes, sorted(services)),
        )
        usage = _Usage()
        input_summary = f"{len(evidence)} evidence items, {len(services)} services"

        raw = await self._call(ctx, prompt, [first], "llm:rca", input_summary, usage)
        try:
            rca = parse_rca(raw)
        except ValidationError as exc:
            errors = validation_errors(exc)
            log.info("INC-%04d diagnoser output invalid, repairing: %s", ctx.incident_id, errors)
            messages = [
                first,
                Message(role="assistant", text=raw),
                Message(role="user", text=repair_message(errors)),
            ]
            raw = await self._call(
                ctx, prompt, messages, "llm:repair", f"{len(errors)} schema errors", usage
            )
            try:
                rca = parse_rca(raw)
            except ValidationError as exc2:
                errs = "; ".join(validation_errors(exc2))
                await self._emit(
                    ctx,
                    TraceStep(
                        agent="diagnoser",
                        step="llm:repair",
                        input_summary="validate repaired output",
                        output_summary=f"still invalid: {errs}"[:500],
                        ok=False,
                    ),
                )
                raise LLMSchemaError(f"RCA output invalid after repair: {errs}", raw) from exc2
        return await self._score(ctx, evidence, rca, kb_match, usage, frozenset(services))

    async def _call(
        self,
        ctx: InvestigationContext,
        prompt: Prompt,
        messages: Sequence[Message],
        step: str,
        input_summary: str,
        usage: _Usage,
    ) -> str:
        started = time.perf_counter()
        try:
            raw, u, cost = await self._gateway.complete_json(
                agent="diagnoser",
                incident_id=ctx.incident_id,
                prompt_version=prompt.version,
                system=prompt.text,
                messages=messages,
                schema=rca_json_schema(),
                tier="rca",
                max_tokens=self._max_tokens,
                timeout_s=self._timeout_s,
            )
        except LLMError as exc:
            await self._emit(
                ctx,
                TraceStep(
                    agent="diagnoser",
                    step=step,
                    input_summary=input_summary,
                    output_summary=f"{type(exc).__name__}: {exc}"[:500],
                    duration_ms=(time.perf_counter() - started) * 1000,
                    ok=False,
                ),
            )
            raise
        usage.add(u, cost)
        await self._emit(
            ctx,
            TraceStep(
                agent="diagnoser",
                step=step,
                input_summary=input_summary,
                output_summary=f"{len(raw)} chars, ${cost:.4f}",
                duration_ms=u.latency_ms or (time.perf_counter() - started) * 1000,
                model=u.model,
                tokens_in=u.input_tokens,
                tokens_out=u.output_tokens,
            ),
        )
        return raw

    async def _score(
        self,
        ctx: InvestigationContext,
        evidence: Sequence[EvidenceItem],
        rca: RCAResult,
        kb_match: float | None,
        usage: _Usage,
        services: frozenset[str],
    ) -> Diagnosis:
        by_ref = {item.ref: item for item in evidence}
        candidates = ctx.assessment.root_candidates
        scored: list[tuple[ScoredHypothesis, GroundingResult]] = []
        for i, h in enumerate(rca.hypotheses, start=1):
            g = verify_hypothesis(h, by_ref, ctx.inventory, services)
            heuristic = scoring.heuristic_agreement(h.root_service, candidates)
            s = ScoredHypothesis(
                rank=i,
                root_service=h.root_service,
                category=h.category,
                explanation=g.displayed_explanation,
                evidence_ids=g.valid_evidence_ids,
                claims=g.claims,
                llm_confidence=h.llm_confidence,
                grounding_score=round(g.grounding_score, 4),
                heuristic_agreement=heuristic,
                kb_match=kb_match,
                final_confidence=round(
                    scoring.confidence(h.llm_confidence, g.grounding_score, heuristic, kb_match), 4
                ),
                status=_status(g),
            )
            scored.append((s, g))

        # Keep the model's ranking, but accepted hypotheses first.
        ordered = sorted(scored, key=lambda sg: sg[0].status != "accepted")
        hypotheses: list[ScoredHypothesis] = []
        for rank, (s, g) in enumerate(ordered, start=1):
            s = _renumber(s, rank)
            hypotheses.append(s)
            await self._emit(
                ctx,
                TraceStep(
                    agent="grounding",
                    step="grounding",
                    input_summary=f"H{rank} {s.root_service}/{s.category}, {len(g.claims)} claims",
                    output_summary=_grounding_summary(s, g)[:500],
                    ok=s.status == "accepted",
                ),
            )

        missing = list(rca.missing_information)
        status: RcaStatus = rca.status
        top = hypotheses[0] if hypotheses else None
        if top is None or top.status != "accepted":
            status = "INCONCLUSIVE"
            missing.append("no hypothesis passed grounding (root service, category, claims)")
        elif top.final_confidence < CONCLUSIVE_MIN:
            status = "INCONCLUSIVE"
            missing.append(
                f"top hypothesis confidence {top.final_confidence:.2f} is below {CONCLUSIVE_MIN}"
            )
        return Diagnosis(
            rca_status=status,
            summary=rca.summary,
            hypotheses=tuple(hypotheses),
            missing_information=tuple(dict.fromkeys(missing)),
            degraded_mode=False,
            tokens_used=usage.tokens,
            cost_usd=round(usage.cost_usd, 6),
        )

    async def _emit(self, ctx: InvestigationContext, step: TraceStep) -> None:
        try:
            await self._trace.emit(ctx.incident_id, step)
        except Exception:  # the trace must never break the diagnosis
            log.exception("trace emit failed for INC-%04d", ctx.incident_id)


def _renumber(s: ScoredHypothesis, rank: int) -> ScoredHypothesis:
    return s if s.rank == rank else replace(s, rank=rank)


__all__ = [
    "CONCLUSIVE_MIN",
    "GROUNDING_MIN",
    "PROMPT_NAME",
    "Diagnoser",
    "build_user_message",
    "candidate_line",
    "parse_rca",
    "repair_message",
    "validation_errors",
]
