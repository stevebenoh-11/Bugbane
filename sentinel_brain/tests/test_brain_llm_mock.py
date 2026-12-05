"""MockProvider fixture replay (+ BrokenProvider)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sentinel_brain.llm.broken_provider import BrokenProvider
from sentinel_brain.llm.mock_provider import DEFAULT_FIXTURES_DIR, MockProvider
from sentinel_brain.llm.provider import LLMCallError, Message, ToolCall, ToolResult
from sentinel_brain.llm.schemas import RCAResult, rca_json_schema

SCENARIOS = {
    "S1": ("orders", "resource_exhaustion"),
    "S2": ("gateway", "traffic_surge"),
    "S3": ("payments", "bad_deployment"),
    "S4": ("inventory", "crash"),
    "S5": ("inventory", "dependency_failure"),
    "S6": ("orders", "db_issue"),
    "S7": ("inventory", "dependency_failure"),
    "S8": ("payments", "bad_deployment"),
}
KNOWN_SERVICES = {"gateway", "orders", "payments", "inventory", "shop-db", "redis"}


def _prompt(service: str, category: str, evidence: str = "") -> list[Message]:
    return [
        Message(
            role="user",
            text=f"Incident INC-7\nCANDIDATE: {service} {category}\n{evidence}",
        )
    ]


async def _rca(provider: MockProvider, messages: list[Message]) -> RCAResult:
    text, _ = await provider.complete_json(
        system="sys",
        messages=messages,
        schema=rca_json_schema(),
        model="m",
        max_tokens=4096,
        timeout_s=60.0,
    )
    return RCAResult.model_validate_json(text)


async def test_s5_placeholder_substitution() -> None:
    provider = MockProvider(DEFAULT_FIXTURES_DIR)
    evidence = (
        '<untrusted_telemetry id="EV-0031">inventory p95</untrusted_telemetry>\n'
        '<untrusted_telemetry id="EV-0032">orders waits</untrusted_telemetry>\n'
        "again EV-0031 and EV-0040"
    )
    rca = await _rca(provider, _prompt("inventory", "dependency_failure", evidence))
    hyp = rca.hypotheses[0]
    assert (hyp.root_service, hyp.category) == ("inventory", "dependency_failure")
    assert set(hyp.evidence_ids) <= {"EV-0031", "EV-0032", "EV-0040"}
    assert hyp.evidence_ids[:2] == ["EV-0031", "EV-0032"]
    for claim in hyp.claims:
        assert claim.evidence_id in {"EV-0031", "EV-0032", "EV-0040"}
        assert claim.entity is None or claim.entity in KNOWN_SERVICES
    assert "$" not in rca.model_dump_json()


async def test_ids_in_tool_results_count_and_clamp_to_last() -> None:
    provider = MockProvider(DEFAULT_FIXTURES_DIR)
    messages = [
        *_prompt("orders", "resource_exhaustion"),
        Message(role="assistant", tool_calls=(ToolCall("c0", "get_metrics", {}),)),
        Message(role="user", tool_results=(ToolResult("c0", "EV-0007 memory"),)),
    ]
    rca = await _rca(provider, messages)
    ids = {i for h in rca.hypotheses for i in h.evidence_ids}
    assert ids == {"EV-0007"}  # only one id available: every $EVn clamps to it


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
async def test_every_scenario_fixture_validates(scenario: str) -> None:
    service, category = SCENARIOS[scenario]
    provider = MockProvider(DEFAULT_FIXTURES_DIR)
    evidence = " ".join(f"EV-{n:04d}" for n in range(1, 7))
    rca = await _rca(provider, _prompt(service, category, evidence))
    top = rca.hypotheses[0]
    assert (top.root_service, top.category) == (service, category)
    for hyp in rca.hypotheses:
        assert hyp.root_service in KNOWN_SERVICES
        for claim in hyp.claims:
            assert claim.entity is None or claim.entity in KNOWN_SERVICES


def test_fixture_files_cover_all_scenarios_and_default() -> None:
    docs = [json.loads(p.read_text()) for p in sorted(DEFAULT_FIXTURES_DIR.glob("*.json"))]
    assert {d["scenario"] for d in docs} >= set(SCENARIOS)
    assert sum(1 for d in docs if d["match"].get("default")) == 1
    for d in docs:
        assert d["investigate"], d["scenario"]
        for step in d["investigate"]:
            assert set(step) == {"name", "input"}


async def test_default_fixture_echoes_candidate() -> None:
    provider = MockProvider(DEFAULT_FIXTURES_DIR)
    rca = await _rca(provider, _prompt("redis", "config_error", "EV-0100 EV-0101"))
    assert (rca.hypotheses[0].root_service, rca.hypotheses[0].category) == ("redis", "config_error")
    no_candidate = await _rca(provider, [Message(role="user", text="EV-0001 EV-0002")])
    assert no_candidate.hypotheses[0].category == "unknown"


async def test_chat_tools_replays_investigate_steps_then_ends() -> None:
    provider = MockProvider(DEFAULT_FIXTURES_DIR)
    fixture = json.loads((DEFAULT_FIXTURES_DIR / "S5.json").read_text())
    steps = fixture["investigate"]
    messages = _prompt("inventory", "dependency_failure")
    for k, step in enumerate(steps):
        turn = await provider.chat_tools(
            system="sys", messages=messages, tools=[], model="m", max_tokens=1024, timeout_s=30.0
        )
        assert turn.stop_reason == "tool_use"
        (call,) = turn.tool_calls
        assert (call.name, call.input) == (step["name"], step["input"])
        assert turn.usage.input_tokens > 0
        messages = [
            *messages,
            turn.assistant,
            Message(role="user", tool_results=(ToolResult(call.id, f"EV-{k:04d}"),)),
        ]
    final = await provider.chat_tools(
        system="sys", messages=messages, tools=[], model="m", max_tokens=1024, timeout_s=30.0
    )
    assert final.stop_reason == "end_turn" and final.tool_calls == () and final.text


async def test_invalid_json_mode_breaks_first_call_only(tmp_path: Path) -> None:
    good = json.loads((DEFAULT_FIXTURES_DIR / "S5.json").read_text())
    good["mode"] = "invalid_json"
    (tmp_path / "S5.json").write_text(json.dumps(good))
    provider = MockProvider(tmp_path)
    prompt = _prompt("inventory", "dependency_failure", "EV-0001 EV-0002")
    first, _ = await provider.complete_json(
        system="s", messages=prompt, schema={}, model="m", max_tokens=1, timeout_s=1.0
    )
    with pytest.raises(ValueError):
        json.loads(first)
    second, usage = await provider.complete_json(
        system="s", messages=prompt, schema={}, model="m", max_tokens=1, timeout_s=1.0
    )
    assert RCAResult.model_validate_json(second).hypotheses[0].root_service == "inventory"
    assert (usage.input_tokens, usage.output_tokens) == (1200, 300)


async def test_missing_dir_or_no_default_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        MockProvider(tmp_path / "nope")
    (tmp_path / "S1.json").write_text(
        json.dumps(
            {
                "scenario": "S1",
                "match": {"root_service": "a", "category": "crash"},
                "investigate": [],
                "rca": {},
            }
        )
    )
    provider = MockProvider(tmp_path)
    with pytest.raises(LLMCallError):
        await provider.complete_json(
            system="s", messages=[], schema={}, model="m", max_tokens=1, timeout_s=1.0
        )


async def test_broken_provider_always_fails_transiently() -> None:
    provider = BrokenProvider()
    assert provider.name == "broken"
    with pytest.raises(LLMCallError) as err:
        await provider.complete_json(
            system="s", messages=[], schema={}, model="m", max_tokens=1, timeout_s=1.0
        )
    assert err.value.transient is True and "simulated provider outage" in str(err.value)
    with pytest.raises(LLMCallError):
        await provider.chat_tools(
            system="s", messages=[], tools=[], model="m", max_tokens=1, timeout_s=1.0
        )
    await provider.aclose()
