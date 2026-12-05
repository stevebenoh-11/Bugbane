"""GroqProvider (D-091) over httpx.MockTransport. The OpenAI-compatible core is shared with Gemini
and covered in depth by test_brain_llm_gemini.py; these tests pin what is Groq-specific (endpoint,
defaults, prices, error labels) and re-run the safety-critical paths through the real pipeline."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from sentinel_brain.bus import EventBus
from sentinel_brain.investigation.diagnoser import Diagnoser
from sentinel_brain.llm import factory
from sentinel_brain.llm.breaker import CircuitBreaker
from sentinel_brain.llm.client import LLMClient
from sentinel_brain.llm.cost import DEFAULT_PRICES, CostMeter, PriceTable
from sentinel_brain.llm.factory import build_gateway, load_llm_config
from sentinel_brain.llm.groq_provider import DEFAULT_BASE_URL, GroqProvider
from sentinel_brain.llm.provider import LLMCallError, LLMUsage, Message, ToolResult
from sentinel_brain.settings import DEFAULT_LLM_CONFIG_PATH, BrainSettings
from sentinel_brain.tests.diagnosis_support import RecordingTrace, context, evidence_items, rca_json
from sentinel_brain.tests.incidents_support import migrated_repo
from sentinel_brain.tests.test_brain_investigation_agent import _s5_incident
from sentinel_brain.tests.test_brain_monitor import World

KEY = "gsk_test_key_never_logged_0123456789"
RCA = "openai/gpt-oss-120b"
FAST = "openai/gpt-oss-20b"
Handler = Callable[[httpx.Request], httpx.Response]


async def _no_sleep(_s: float) -> None:
    return None


def _provider(handler: Handler) -> tuple[GroqProvider, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(record))
    return GroqProvider(KEY, client=client, sleep=_no_sleep), seen


def _completion(
    content: str | None = None,
    *,
    tool_calls: list[dict[str, Any]] | None = None,
    finish: str = "stop",
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return {
        "id": "chatcmpl-groq",
        "model": RCA,
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 120, "total_tokens": 1020},
    }


def _body(req: httpx.Request) -> dict[str, Any]:
    data = json.loads(req.content)
    assert isinstance(data, dict)
    return data


async def test_complete_json_hits_groq_with_key_only_in_header() -> None:
    provider, seen = _provider(lambda _r: httpx.Response(200, json=_completion('{"x": 1}')))
    text, usage = await provider.complete_json(
        system="sys",
        messages=[Message(role="user", text="hi")],
        schema={"type": "object"},
        model=RCA,
        max_tokens=256,
        timeout_s=10.0,
    )
    assert text == '{"x": 1}'
    assert (usage.model, usage.input_tokens, usage.output_tokens) == (RCA, 900, 120)
    req = seen[0]
    assert str(req.url) == DEFAULT_BASE_URL + "chat/completions"
    assert str(req.url).startswith("https://api.groq.com/openai/v1/")
    assert req.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in req.content.decode() and KEY not in repr(provider)
    body = _body(req)
    assert body["reasoning_effort"] == "low"
    assert body["response_format"]["type"] == "json_schema"
    await provider.aclose()


async def test_errors_are_labelled_groq_and_never_carry_the_key() -> None:
    provider, _ = _provider(lambda _r: httpx.Response(401, json={"error": {"message": "bad key"}}))
    with pytest.raises(LLMCallError) as info:
        await provider.complete_json(
            system="s",
            messages=[Message(role="user", text="x")],
            schema={},
            model=RCA,
            max_tokens=8,
            timeout_s=5,
        )
    assert str(info.value).startswith("groq HTTP 401") and info.value.transient is False
    assert KEY not in str(info.value)


async def test_tool_round_trip_without_extra_content() -> None:
    calls = [
        {
            "id": "call_abc",
            "type": "function",
            "function": {"name": "get_logs", "arguments": '{"service":"orders"}'},
        }
    ]
    provider, _ = _provider(
        lambda _r: httpx.Response(
            200, json=_completion(None, tool_calls=calls, finish="tool_calls")
        )
    )
    turn = await provider.chat_tools(
        system="s",
        messages=[Message(role="user", text="go")],
        tools=[],
        model=RCA,
        max_tokens=64,
        timeout_s=5,
    )
    assert [(c.id, c.name, c.input) for c in turn.tool_calls] == [
        ("call_abc", "get_logs", {"service": "orders"})
    ]
    provider2, seen = _provider(lambda _r: httpx.Response(200, json=_completion("done")))
    await provider2.chat_tools(
        system="s",
        messages=[
            Message(role="user", text="go"),
            turn.assistant,
            Message(role="user", tool_results=(ToolResult("call_abc", "12 lines"),)),
        ],
        tools=[],
        model=RCA,
        max_tokens=64,
        timeout_s=5,
    )
    sent = _body(seen[0])["messages"]
    assert sent[2]["tool_calls"] == calls
    assert sent[3] == {"role": "tool", "tool_call_id": "call_abc", "content": "12 lines"}


def test_settings_defaults_factory_and_key_hidden(caplog: pytest.LogCaptureFixture) -> None:
    s = BrainSettings.from_env({"LLM_PROVIDER": "groq", "GROQ_API_KEY": KEY})
    assert (s.llm_model_rca, s.llm_model_fast) == (RCA, FAST)
    assert KEY not in repr(s) and "groq_api_key=set" in repr(s)
    caplog.set_level(logging.DEBUG)
    gw = build_gateway(s)
    assert gw.active == "groq" and gw.status == "ok"
    assert KEY not in caplog.text
    assert build_gateway(BrainSettings.from_env({"LLM_PROVIDER": "groq"})).status == "disabled"
    assert load_llm_config(DEFAULT_LLM_CONFIG_PATH).groq_reasoning_effort == "low"


def test_groq_prices_are_in_both_tables_and_marked_as_estimates() -> None:
    shipped = load_llm_config(DEFAULT_LLM_CONFIG_PATH).prices
    for model in (RCA, FAST):
        assert shipped.price(model) == DEFAULT_PRICES[model]
    assert "Groq (LLM_PROVIDER=groq, D-091). ESTIMATE" in DEFAULT_LLM_CONFIG_PATH.read_text(
        encoding="utf-8"
    )
    meter = CostMeter(PriceTable(DEFAULT_PRICES), daily_budget_usd=5.0)
    assert meter.cost(LLMUsage(RCA, 1_000_000, 1_000_000)) == pytest.approx(0.75)


async def test_bad_json_is_repaired_once_through_the_diagnoser() -> None:
    replies = iter([_completion('{"status": "CONCLUSIVE", "summary": 3}'), _completion(rca_json())])
    provider, seen = _provider(lambda _r: httpx.Response(200, json=next(replies)))
    client = LLMClient(
        provider,
        model_rca=RCA,
        model_fast=FAST,
        breaker=CircuitBreaker(failure_threshold=3, open_s=60),
        meter=CostMeter(PriceTable(DEFAULT_PRICES), daily_budget_usd=5.0),
        configured="groq",
    )
    d = await Diagnoser(client, RecordingTrace()).diagnose(
        context(), evidence_items(), "orders leaks."
    )
    assert d.rca_status == "CONCLUSIVE" and len(seen) == 2


async def test_timeout_falls_back_to_deterministic_rca(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    client = httpx.AsyncClient(transport=httpx.MockTransport(timeout))
    monkeypatch.setattr(
        factory,
        "GroqProvider",
        lambda key, **kw: GroqProvider(key, client=client, sleep=_no_sleep, **kw),
    )
    world = World()
    bus = EventBus(clock=lambda: world.now)
    settings = BrainSettings.from_env({"LLM_PROVIDER": "groq", "GROQ_API_KEY": KEY})
    async with migrated_repo(tmp_path) as repo:
        incident_id, agent = await _s5_incident(repo, world, bus, settings, via_hook=False)
        detail = await repo.incident_detail(incident_id)
        assert detail is not None
        assert detail.state == "DIAGNOSED" and detail.degraded_mode is True
        assert agent.degraded_mode is True
        assert detail.hypotheses[0]["root_service"] == "inventory"
