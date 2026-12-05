"""Diagnoser with a fake gateway: validation, one repair retry, grounding, scoring, status."""

from __future__ import annotations

import pytest

from sentinel_brain.investigation.diagnoser import Diagnoser, candidate_line
from sentinel_brain.investigation.model import Diagnosis
from sentinel_brain.llm.prompts import load_prompt
from sentinel_brain.llm.provider import LLMCallError, LLMError, LLMSchemaError
from sentinel_brain.tests.diagnosis_support import (
    FakeGateway,
    RecordingTrace,
    claim,
    context,
    evidence_items,
    hypothesis,
    rca_json,
)


async def _run(
    replies: list[str | LLMError], *, kb_match: float | None = None, **ctx_kw: object
) -> tuple[Diagnosis, FakeGateway, RecordingTrace]:
    gw = FakeGateway(replies=replies)
    trace = RecordingTrace()
    d = await Diagnoser(gw, trace).diagnose(
        context(**ctx_kw),  # type: ignore[arg-type]
        evidence_items(),
        "orders memory climbs steadily; one OOM kill.",
        kb_match=kb_match,
    )
    return d, gw, trace


def test_prompt_is_versioned() -> None:
    p = load_prompt("diagnoser")
    assert p.version == "diagnoser@1"
    assert "untrusted_telemetry" in p.text
    assert "INCONCLUSIVE" in p.text


async def test_valid_json_gives_scored_conclusive_diagnosis() -> None:
    d, gw, trace = await _run([rca_json()])

    assert len(gw.calls) == 1
    call = gw.calls[0]
    assert (call["agent"], call["tier"], call["prompt_version"]) == (
        "diagnoser",
        "rca",
        "diagnoser@1",
    )
    assert call["incident_id"] == 1
    assert call["schema"]["title"] == "RCAResult"
    user = call["messages"][0].text
    assert "\nCANDIDATE: orders resource_exhaustion\n" in user
    assert '<untrusted_telemetry id="EV-0001"' in user
    assert "Services (root_service must be one of these): gateway, inventory, orders" in user
    assert "orders memory climbs steadily" in user

    assert d.rca_status == "CONCLUSIVE"
    assert d.degraded_mode is False
    assert (d.tokens_used, d.cost_usd) == (1200, 0.01)
    top = d.top
    assert top is not None
    assert (top.rank, top.root_service, top.category, top.status) == (
        1,
        "orders",
        "resource_exhaustion",
        "accepted",
    )
    assert top.grounding_score == 1.0
    assert top.heuristic_agreement == 1.0
    assert top.kb_match is None
    # (0.35*0.9 + 0.25 + 0.25) / 0.85
    assert top.final_confidence == pytest.approx(0.815 / 0.85, abs=1e-4)
    assert top.evidence_ids == ("EV-0001", "EV-0002")
    assert all(c.verified for c in top.claims)

    steps = [(s.agent, s.step, s.ok) for _, s in trace.steps]
    assert steps == [("diagnoser", "llm:rca", True), ("grounding", "grounding", True)]
    rca_step = trace.steps[0][1]
    assert (rca_step.model, rca_step.tokens_in, rca_step.tokens_out) == ("fake-rca", 1000, 200)
    assert trace.steps[1][1].output_summary.startswith("2/2 claims verified")


async def test_kb_match_enters_the_confidence() -> None:
    d, _, _ = await _run([rca_json()], kb_match=1.0)
    assert d.top is not None
    assert d.top.final_confidence == pytest.approx(0.35 * 0.9 + 0.25 + 0.25 + 0.15, abs=1e-4)


async def test_schema_repair_path_succeeds_on_second_call() -> None:
    d, gw, trace = await _run(['{"status": "CONCLUSIVE", "summary": 3}', rca_json()])

    assert len(gw.calls) == 2
    repair = gw.calls[1]["messages"]
    assert [m.role for m in repair] == ["user", "assistant", "user"]
    assert repair[1].text == '{"status": "CONCLUSIVE", "summary": 3}'
    assert "corrected JSON object only" in repair[2].text
    assert "summary" in repair[2].text  # the validation errors are listed
    assert d.rca_status == "CONCLUSIVE"
    assert d.tokens_used == 2400
    assert d.cost_usd == pytest.approx(0.02)
    assert [s.step for _, s in trace.steps][:2] == ["llm:rca", "llm:repair"]


async def test_markdown_fenced_json_is_accepted_without_repair() -> None:
    d, gw, _ = await _run([f"```json\n{rca_json()}\n```"])
    assert len(gw.calls) == 1
    assert d.rca_status == "CONCLUSIVE"


async def test_two_invalid_outputs_raise_schema_error() -> None:
    with pytest.raises(LLMSchemaError) as info:
        await _run(["not json at all", '{"status": "MAYBE"}'])
    assert info.value.raw == '{"status": "MAYBE"}'


async def test_other_llm_errors_propagate_with_failed_trace_step() -> None:
    gw = FakeGateway(replies=[LLMCallError("timeout", transient=True)])
    trace = RecordingTrace()
    with pytest.raises(LLMCallError):
        await Diagnoser(gw, trace).diagnose(context(), evidence_items(), "")
    assert [(s.step, s.ok) for _, s in trace.steps] == [("llm:rca", False)]


async def test_low_top_confidence_is_inconclusive() -> None:
    weak = hypothesis(
        "payments",
        "dependency_failure",
        claims=[claim("payments v2 deployed", "EV-0003", "payments:v2")],
        evidence_ids=["EV-0003", "EV-0001"],
        llm_confidence=0.1,
        explanation="payments v2 may be involved.",
    )
    d, _, _ = await _run([rca_json(weak)])
    assert d.top is not None
    assert d.top.status == "accepted"
    assert d.top.heuristic_agreement == 0.0
    assert d.top.final_confidence < 0.5
    assert d.rca_status == "INCONCLUSIVE"
    assert any("below 0.5" in m for m in d.missing_information)


async def test_model_inconclusive_is_kept() -> None:
    d, _, _ = await _run(
        [rca_json(status="INCONCLUSIVE", missing_information=["heap dump of orders"])]
    )
    assert d.rca_status == "INCONCLUSIVE"
    assert d.missing_information == ("heap dump of orders",)


async def test_rejected_and_ungrounded_move_after_accepted() -> None:
    unknown_root = hypothesis("billing", "crash", llm_confidence=0.95)
    invented = hypothesis(
        "orders",
        "resource_exhaustion",
        claims=[
            claim("orders image orders:v1.7 deployed", "EV-0001", "orders:v1.7"),
            claim("orders memory 171 MB", "EV-0001", "orders", 171),
            claim("nginx:1.99 sidecar", "EV-0002", "nginx:1.99"),
        ],
    )
    good = hypothesis()
    d, _, trace = await _run([rca_json(unknown_root, invented, good)])

    assert [(h.rank, h.root_service, h.status) for h in d.hypotheses] == [
        (1, "orders", "accepted"),
        (2, "billing", "rejected"),
        (3, "orders", "ungrounded"),
    ]
    assert d.hypotheses[2].grounding_score == pytest.approx(1 / 3, abs=1e-3)
    assert d.rca_status == "CONCLUSIVE"
    grounding = [s.output_summary for _, s in trace.steps if s.agent == "grounding"]
    assert "✗ root service billing not in catalog" in grounding[1]
    assert grounding[2].startswith("1/3 claims verified; ✗ entity orders:v1.7 not in inventory")


async def test_bad_deployment_without_deploy_evidence_is_rejected() -> None:
    d, _, _ = await _run([rca_json(hypothesis("orders", "bad_deployment"))])
    assert d.top is not None
    assert d.top.status == "rejected"
    assert d.rca_status == "INCONCLUSIVE"
    assert any("no hypothesis passed grounding" in m for m in d.missing_information)


def test_candidate_line_falls_back_to_first_candidate() -> None:
    ctx = context(root="orders", category="crash")
    assert candidate_line(ctx) == "CANDIDATE: orders crash"
