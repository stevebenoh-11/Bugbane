"""OllamaProvider over httpx.MockTransport."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from sentinel_brain.llm.ollama_provider import OllamaProvider
from sentinel_brain.llm.provider import LLMCallError, Message, ToolCall, ToolResult, ToolSpec

BASE = "http://ollama.test:11434"
Handler = Callable[[httpx.Request], httpx.Response]


def _provider(handler: Handler) -> tuple[OllamaProvider, list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []

    def record(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/api/chat"
        seen.append(json.loads(request.content))
        return handler(request)

    client = httpx.AsyncClient(base_url=BASE, transport=httpx.MockTransport(record))
    return OllamaProvider(BASE, client=client), seen


def _reply(message: dict[str, Any], done_reason: str = "stop") -> Handler:
    body = {
        "model": "qwen2.5:7b",
        "message": {"role": "assistant", **message},
        "done": True,
        "done_reason": done_reason,
        "prompt_eval_count": 321,
        "eval_count": 45,
    }
    return lambda _req: httpx.Response(200, json=body)


SCHEMA = {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]}


async def test_complete_json() -> None:
    provider, seen = _provider(_reply({"content": '{"x": 1}'}))
    text, usage = await provider.complete_json(
        system="sys",
        messages=[Message(role="user", text="hi")],
        schema=SCHEMA,
        model="qwen2.5:7b",
        max_tokens=512,
        timeout_s=10.0,
    )
    assert text == '{"x": 1}'
    assert (usage.model, usage.input_tokens, usage.output_tokens) == ("qwen2.5:7b", 321, 45)
    body = seen[0]
    assert body["stream"] is False and body["model"] == "qwen2.5:7b"
    assert body["format"]["type"] == "object" and body["format"]["required"] == ["x"]
    assert body["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
    ]
    assert body["options"]["num_predict"] == 512
    assert "tools" not in body
    await provider.aclose()


async def test_chat_tools_parses_calls_and_round_trips_results() -> None:
    provider, seen = _provider(
        _reply(
            {
                "content": "",
                "tool_calls": [
                    {"function": {"name": "get_logs", "arguments": {"service": "orders"}}},
                    {"function": {"name": "get_events", "arguments": '{"service": "orders"}'}},
                ],
            }
        )
    )
    spec = ToolSpec("get_logs", "Logs.", {"type": "object", "properties": {}, "required": []})
    history = [
        Message(role="user", text="Investigate."),
        Message(role="assistant", text="", tool_calls=(ToolCall("call_0", "get_logs", {"a": 1}),)),
        Message(role="user", tool_results=(ToolResult("call_0", "log lines"),)),
    ]
    turn = await provider.chat_tools(
        system="sys", messages=history, tools=[spec], model="m", max_tokens=256, timeout_s=5.0
    )
    assert turn.stop_reason == "tool_use"
    assert [c.name for c in turn.tool_calls] == ["get_logs", "get_events"]
    assert turn.tool_calls[1].input == {"service": "orders"}
    assert len({c.id for c in turn.tool_calls}) == 2
    assert all(c.id.startswith("call_") for c in turn.tool_calls)
    body = seen[0]
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "get_logs",
                "description": "Logs.",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        }
    ]
    msgs = body["messages"]
    assert msgs[2] == {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"function": {"name": "get_logs", "arguments": {"a": 1}}}],
    }
    assert msgs[3] == {"role": "tool", "content": "log lines", "tool_name": "get_logs"}
    await provider.aclose()


async def test_chat_tools_text_turn_is_end_turn() -> None:
    provider, _ = _provider(_reply({"content": "Done."}))
    turn = await provider.chat_tools(
        system="s",
        messages=[Message(role="user", text="x")],
        tools=[],
        model="m",
        max_tokens=64,
        timeout_s=5.0,
    )
    assert turn.stop_reason == "end_turn" and turn.text == "Done." and turn.tool_calls == ()


async def test_length_stop_is_permanent_error() -> None:
    provider, _ = _provider(_reply({"content": '{"x": '}, done_reason="length"))
    with pytest.raises(LLMCallError) as err:
        await provider.complete_json(
            system="s", messages=[], schema=SCHEMA, model="m", max_tokens=8, timeout_s=5.0
        )
    assert err.value.transient is False


def _raise(exc: Exception) -> Handler:
    def handler(_req: httpx.Request) -> httpx.Response:
        raise exc

    return handler


@pytest.mark.parametrize(
    ("handler", "transient"),
    [
        (_raise(httpx.ConnectError("refused")), True),
        (_raise(httpx.ReadTimeout("slow")), True),
        (lambda _r: httpx.Response(503, text="loading model"), True),
        (lambda _r: httpx.Response(500, text="boom"), True),
        (lambda _r: httpx.Response(404, json={"error": "model 'm' not found"}), False),
        (lambda _r: httpx.Response(200, text="not json"), False),
    ],
)
async def test_errors(handler: Handler, transient: bool) -> None:
    provider, _ = _provider(handler)
    with pytest.raises(LLMCallError) as err:
        await provider.complete_json(
            system="s", messages=[], schema=SCHEMA, model="m", max_tokens=8, timeout_s=5.0
        )
    assert err.value.transient is transient


async def test_owned_client_is_closed() -> None:
    provider = OllamaProvider(BASE)
    assert provider.name == "ollama"
    await provider.aclose()
