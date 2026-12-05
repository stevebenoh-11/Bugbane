"""AnthropicProvider against a fake SDK client: request shape, response parsing, error mapping."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest

from sentinel_brain.llm.anthropic_provider import FALLBACK_BETA, AnthropicProvider
from sentinel_brain.llm.provider import (
    LLMCallError,
    Message,
    ToolCall,
    ToolResult,
    ToolSpec,
)
from sentinel_brain.llm.schemas import rca_json_schema

RCA = "claude-sonnet-5-5"
FAST = "claude-haiku-5-5"
REQ = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def _usage(**kw: int | None) -> SimpleNamespace:
    base: dict[str, int | None] = {
        "input_tokens": 100,
        "output_tokens": 20,
        "cache_read_input_tokens": None,
        "cache_creation_input_tokens": 50,
    }
    base.update(kw)
    return SimpleNamespace(**base)


def _response(
    content: list[Any], stop_reason: str = "end_turn", model: str = RCA, **extra: Any
) -> SimpleNamespace:
    return SimpleNamespace(
        content=content, stop_reason=stop_reason, usage=_usage(), model=model, **extra
    )


def _text(text: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text)


class FakeMessages:
    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = outcomes
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class FakeClient:
    def __init__(self, *outcomes: Any) -> None:
        self.messages = FakeMessages(list(outcomes))
        self.beta = SimpleNamespace(messages=self.messages)
        self.timeouts: list[float] = []
        self.closed = False

    def with_options(self, **kwargs: Any) -> FakeClient:
        self.timeouts.append(kwargs["timeout"])
        return self

    async def close(self) -> None:
        self.closed = True

    @property
    def last(self) -> dict[str, Any]:
        return self.messages.calls[-1]


def _provider(client: FakeClient, **kw: Any) -> AnthropicProvider:
    return AnthropicProvider("sk-test-not-a-real-key", client=client, **kw)


async def _json(provider: AnthropicProvider, model: str = RCA) -> tuple[str, Any]:
    return await provider.complete_json(
        system="You are Sentinel.",
        messages=[Message(role="user", text="CANDIDATE: inventory dependency_failure")],
        schema=rca_json_schema(),
        model=model,
        max_tokens=4096,
        timeout_s=60.0,
    )


async def test_complete_json_request_shape_and_result() -> None:
    client = FakeClient(
        _response(
            [
                SimpleNamespace(type="thinking", thinking="", signature="s"),
                _text('{"a":'),
                _text("1}"),
            ]
        )
    )
    text, usage = await _json(_provider(client))
    assert text == '{"a":1}'
    call = client.last
    assert client.timeouts == [60.0]
    assert call["model"] == RCA and call["max_tokens"] == 4096
    assert call["system"] == [
        {"type": "text", "text": "You are Sentinel.", "cache_control": {"type": "ephemeral"}}
    ]
    assert call["messages"] == [
        {
            "role": "user",
            "content": [{"type": "text", "text": "CANDIDATE: inventory dependency_failure"}],
        }
    ]
    fmt = call["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"]["additionalProperties"] is False
    assert call["output_config"]["effort"] == "medium"
    for banned in ("temperature", "top_p", "top_k", "thinking", "tools", "tool_choice"):
        assert banned not in call
    # Sonnet 5.5: server-side refusal fallback through the beta endpoint
    assert call["betas"] == [FALLBACK_BETA] and call["fallbacks"] == "default"
    assert usage.model == RCA
    assert (usage.input_tokens, usage.output_tokens) == (100, 20)
    assert (usage.cache_read_tokens, usage.cache_write_tokens) == (0, 50)
    assert usage.latency_ms >= 0


async def test_no_fallback_param_for_haiku_or_when_disabled() -> None:
    client = FakeClient(_response([_text("{}")], model=FAST), _response([_text("{}")]))
    await _json(_provider(client), model=FAST)
    assert "fallbacks" not in client.last and "betas" not in client.last
    await _json(_provider(client, refusal_fallback=False, effort="low"), model=RCA)
    assert "fallbacks" not in client.last and "betas" not in client.last
    assert client.last["output_config"]["effort"] == "low"


async def test_usage_reports_the_model_that_served_the_request() -> None:
    client = FakeClient(_response([_text("{}")], model="claude-sonnet-5"))
    _, usage = await _json(_provider(client))
    assert usage.model == "claude-sonnet-5"


async def test_chat_tools_request_shape_and_turn() -> None:
    raw = [
        SimpleNamespace(type="thinking", thinking="", signature="sig"),
        _text("Checking logs."),
        SimpleNamespace(
            type="tool_use", id="toolu_1", name="get_logs", input={"service": "orders"}
        ),
    ]
    client = FakeClient(_response(raw, stop_reason="tool_use"))
    spec = ToolSpec(
        name="get_logs",
        description="Recent logs of one service.",
        input_schema={
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "level": {"type": "string", "default": None},
            },
            "required": ["service"],
        },
    )
    turn = await _provider(client).chat_tools(
        system="sys",
        messages=[Message(role="user", text="Investigate.")],
        tools=[spec],
        model=RCA,
        max_tokens=2048,
        timeout_s=30.0,
    )
    call = client.last
    assert client.timeouts == [30.0]
    assert call["tool_choice"] == {"type": "auto"}
    (tool,) = call["tools"]
    assert tool["name"] == "get_logs" and tool["strict"] is True
    assert tool["description"] == "Recent logs of one service."
    assert tool["input_schema"]["additionalProperties"] is False
    assert sorted(tool["input_schema"]["required"]) == ["level", "service"]
    assert "temperature" not in call and "thinking" not in call
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}

    assert turn.stop_reason == "tool_use"
    assert turn.text == "Checking logs."
    assert turn.tool_calls == (
        ToolCall(id="toolu_1", name="get_logs", input={"service": "orders"}),
    )
    assert turn.assistant.role == "assistant"
    assert turn.assistant.provider_payload == raw


async def test_transcript_round_trip_payload_verbatim_and_single_tool_result_message() -> None:
    raw = [
        SimpleNamespace(type="thinking", thinking="", signature="sig"),
        SimpleNamespace(type="tool_use", id="toolu_1", name="get_logs", input={}),
        SimpleNamespace(type="tool_use", id="toolu_2", name="get_events", input={}),
    ]
    client = FakeClient(_response([_text("done")]))
    history = [
        Message(role="user", text="Investigate."),
        Message(
            role="assistant",
            tool_calls=(ToolCall("toolu_1", "get_logs", {}), ToolCall("toolu_2", "get_events", {})),
            provider_payload=raw,
        ),
        Message(
            role="user",
            tool_results=(
                ToolResult("toolu_1", '<untrusted_telemetry id="EV-0001">x</untrusted_telemetry>'),
                ToolResult("toolu_2", "unknown service", is_error=True),
            ),
        ),
        # an assistant turn built by hand (no payload) becomes text + tool_use blocks
        Message(
            role="assistant", text="hmm", tool_calls=(ToolCall("toolu_3", "get_logs", {"a": 1}),)
        ),
        Message(role="user", tool_results=(ToolResult("toolu_3", "ok"),), text="Conclude now."),
    ]
    turn = await _provider(client).chat_tools(
        system="sys", messages=history, tools=[], model=RCA, max_tokens=1024, timeout_s=30.0
    )
    assert turn.stop_reason == "end_turn" and turn.tool_calls == ()
    sent = client.last["messages"]
    assert len(sent) == 5
    assert sent[1] == {"role": "assistant", "content": raw}
    assert sent[1]["content"] is not None and sent[1]["content"][0] is raw[0]
    assert sent[2] == {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "toolu_1",
                "content": '<untrusted_telemetry id="EV-0001">x</untrusted_telemetry>',
            },
            {
                "type": "tool_result",
                "tool_use_id": "toolu_2",
                "content": "unknown service",
                "is_error": True,
            },
        ],
    }
    assert sent[3] == {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "hmm"},
            {"type": "tool_use", "id": "toolu_3", "name": "get_logs", "input": {"a": 1}},
        ],
    }
    # user text after a tool result goes after the last tool_result block, never inside it
    assert sent[4]["content"][-1] == {"type": "text", "text": "Conclude now."}
    assert "tools" not in client.last  # no tools offered -> no tools/tool_choice sent


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
async def test_refusal_and_max_tokens_are_permanent_errors(stop: str) -> None:
    extra: dict[str, Any] = {}
    if stop == "refusal":
        extra["stop_details"] = SimpleNamespace(category="cyber", explanation="x")
    client = FakeClient(_response([_text("{")], stop_reason=stop, **extra))
    with pytest.raises(LLMCallError) as err:
        await _json(_provider(client))
    assert err.value.transient is False
    assert stop.replace("_", " ") in str(err.value) or stop in str(err.value)


def _status(cls: type[anthropic.APIStatusError], status: int) -> anthropic.APIStatusError:
    body = {"type": "error", "error": {"type": "x", "message": "boom"}}
    return cls("boom", response=httpx2.Response(status, request=REQ), body=body)


@pytest.mark.parametrize(
    ("exc", "transient"),
    [
        (_status(anthropic.AuthenticationError, 401), False),
        (_status(anthropic.PermissionDeniedError, 403), False),
        (_status(anthropic.BadRequestError, 400), False),
        (_status(anthropic.NotFoundError, 404), False),
        (_status(anthropic.UnprocessableEntityError, 422), False),
        (_status(anthropic.RateLimitError, 429), True),
        (_status(anthropic.InternalServerError, 500), True),
        (_status(anthropic.OverloadedError, 529), True),
        (_status(anthropic.APIStatusError, 502), True),
        (anthropic.APITimeoutError(request=REQ), True),
        (anthropic.APIConnectionError(request=REQ), True),
    ],
)
async def test_error_mapping(exc: Exception, transient: bool) -> None:
    client = FakeClient(exc)
    with pytest.raises(LLMCallError) as err:
        await _json(_provider(client))
    assert err.value.transient is transient
    assert "sk-test" not in str(err.value)
    assert err.value.__cause__ is exc


async def test_aclose_closes_owned_client_only() -> None:
    injected = FakeClient()
    await _provider(injected).aclose()
    assert injected.closed is False
    owned = AnthropicProvider("sk-test-not-a-real-key")  # real SDK client, no network on init
    assert owned.name == "anthropic"
    await owned.aclose()


# ---------- the real SDK client over a mock HTTP transport (no network) ----------


def _api_message(content: list[dict[str, Any]], stop_reason: str) -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": RCA,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {
            "input_tokens": 10,
            "output_tokens": 5,
            "cache_read_input_tokens": 3,
            "cache_creation_input_tokens": None,
        },
    }


async def test_real_sdk_serializes_payload_round_trip_and_fallback_beta() -> None:
    seen: list[httpx2.Request] = []
    replies = [
        _api_message(
            [
                {"type": "thinking", "thinking": "", "signature": "sig-abc"},
                {
                    "type": "tool_use",
                    "id": "toolu_9",
                    "name": "get_logs",
                    "input": {"service": "x"},
                },
            ],
            "tool_use",
        ),
        _api_message([{"type": "text", "text": "done"}], "end_turn"),
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=replies.pop(0))

    sdk = anthropic.AsyncAnthropic(
        api_key="sk-test-not-a-real-key",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    provider = AnthropicProvider(None, client=sdk)
    spec = ToolSpec(
        "get_logs", "Logs.", {"type": "object", "properties": {"service": {"type": "string"}}}
    )
    history = [Message(role="user", text="go")]
    turn = await provider.chat_tools(
        system="sys", messages=history, tools=[spec], model=RCA, max_tokens=512, timeout_s=5.0
    )
    assert turn.tool_calls == (ToolCall("toolu_9", "get_logs", {"service": "x"}),)
    assert turn.usage.cache_read_tokens == 3 and turn.usage.cache_write_tokens == 0
    history += [turn.assistant, Message(role="user", tool_results=(ToolResult("toolu_9", "ok"),))]
    final = await provider.chat_tools(
        system="sys", messages=history, tools=[spec], model=RCA, max_tokens=512, timeout_s=5.0
    )
    assert final.text == "done" and final.stop_reason == "end_turn"

    first, second = (json.loads(r.content) for r in seen)
    assert FALLBACK_BETA in seen[0].headers["anthropic-beta"]
    assert first["fallbacks"] == "default"
    assert first["tools"][0]["strict"] is True and first["tool_choice"] == {"type": "auto"}
    assert "temperature" not in first and "thinking" not in first
    # the SDK block objects in provider_payload serialize back unchanged (signature included)
    assert second["messages"][1]["content"][0] == {
        "type": "thinking",
        "thinking": "",
        "signature": "sig-abc",
    }
    assert second["messages"][2]["content"] == [
        {"type": "tool_result", "tool_use_id": "toolu_9", "content": "ok"}
    ]
    await sdk.close()


async def test_real_sdk_overloaded_maps_to_transient() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        body = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
        return httpx2.Response(529, json=body)

    sdk = anthropic.AsyncAnthropic(
        api_key="sk-test-not-a-real-key",
        max_retries=0,
        http_client=anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler)),
    )
    with pytest.raises(LLMCallError) as err:
        await _json(AnthropicProvider(None, client=sdk), model=FAST)
    assert err.value.transient is True and "529" in str(err.value)
    await sdk.close()
