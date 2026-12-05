"""Anthropic Messages API provider (official `anthropic` SDK, async client).

Request rules for the Claude 5.5 models this project targets:
- no `temperature` / `top_p` / `top_k`, no assistant prefill, no `thinking` field (adaptive thinking
  is the default; `{"type": "disabled"}` is a 400) - depth is set with `output_config.effort`;
- `tool_choice` is `auto` (forced `any` / `tool` is a 400); tools are `strict: true`;
- structured RCA output uses `output_config.format` with a strict JSON schema;
- assistant turns are sent back verbatim (`provider_payload` = `response.content`) so thinking
  blocks survive across tool turns;
- the system prompt is cached (`cache_control: ephemeral`), it is the stable prefix.

Retries: the SDK retries transient failures (429, 5xx, connection, timeout) twice with backoff
(`max_retries=2`); this module does not add a loop. The circuit breaker lives in `LLMClient`.

Refusal fallback: for Sonnet/Opus models the request goes through the beta endpoint with
`fallbacks: "default"` (beta `server-side-fallback-2026-07-01`), so a policy decline is re-run
server-side on Anthropic's recommended fallback model. Haiku has no server-side fallback, so it is
never sent there. A final `stop_reason == "refusal"` still raises.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

import anthropic

from sentinel_brain.llm.jsonschema import strict_schema
from sentinel_brain.llm.provider import (
    LLMCallError,
    LLMUsage,
    Message,
    ToolCall,
    ToolSpec,
    ToolTurn,
)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
_API_MESSAGE_MAX = 200


def _supports_fallback(model: str) -> bool:
    # Haiku 5.5: no server-side fallback (a fallback list is a 400, "default" does nothing).
    return "haiku" not in model


def to_api_messages(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """Neutral transcript -> Messages API `messages`."""
    out: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "assistant":
            if msg.provider_payload is not None:
                out.append({"role": "assistant", "content": msg.provider_payload})
                continue
            blocks: list[dict[str, Any]] = []
            if msg.text:
                blocks.append({"type": "text", "text": msg.text})
            blocks.extend(
                {"type": "tool_use", "id": c.id, "name": c.name, "input": c.input}
                for c in msg.tool_calls
            )
            out.append({"role": "assistant", "content": blocks})
            continue
        content: list[dict[str, Any]] = []
        for result in msg.tool_results:
            block: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": result.tool_call_id,
                "content": result.content,
            }
            if result.is_error:
                block["is_error"] = True
            content.append(block)
        if msg.text:
            # after the last tool_result, never inside one (it would read as untrusted data)
            content.append({"type": "text", "text": msg.text})
        out.append({"role": "user", "content": content})
    return out


def _tool_param(spec: ToolSpec) -> dict[str, Any]:
    return {
        "name": spec.name,
        "description": spec.description,
        "input_schema": strict_schema(spec.input_schema),
        "strict": True,
    }


def _usage(response: Any, model: str, started: float) -> LLMUsage:
    u = getattr(response, "usage", None)

    def tokens(name: str) -> int:
        value = getattr(u, name, None) if u is not None else None
        return int(value) if value else 0

    return LLMUsage(
        # the model that actually served the request (differs after a server-side fallback)
        model=getattr(response, "model", None) or model,
        input_tokens=tokens("input_tokens"),
        output_tokens=tokens("output_tokens"),
        cache_read_tokens=tokens("cache_read_input_tokens"),
        cache_write_tokens=tokens("cache_creation_input_tokens"),
        latency_ms=(time.perf_counter() - started) * 1000.0,
    )


def _check_stop(response: Any) -> str:
    stop = str(getattr(response, "stop_reason", None) or "end_turn")
    if stop == "refusal":
        details = getattr(response, "stop_details", None)
        category = getattr(details, "category", None) if details is not None else None
        raise LLMCallError(
            f"anthropic stop_reason=refusal (category={category or 'unspecified'})",
            transient=False,
        )
    if stop == "max_tokens":
        raise LLMCallError(
            "anthropic stop_reason=max_tokens: output truncated, raise max_tokens",
            transient=False,
        )
    return stop


def _text(response: Any, sep: str) -> str:
    return sep.join(
        block.text for block in response.content if getattr(block, "type", None) == "text"
    )


def _map_error(exc: anthropic.AnthropicError) -> LLMCallError:
    """SDK exception -> LLMCallError. Messages carry status/type only, never credentials."""
    name = type(exc).__name__
    if isinstance(exc, anthropic.APIStatusError):
        detail = f"anthropic {name} (HTTP {exc.status_code})"
        api_message = getattr(exc, "api_message", None)
        if isinstance(api_message, str) and api_message:
            detail += f": {api_message[:_API_MESSAGE_MAX]}"
        if isinstance(
            exc,
            anthropic.AuthenticationError
            | anthropic.PermissionDeniedError
            | anthropic.BadRequestError
            | anthropic.NotFoundError,
        ):
            return LLMCallError(detail, transient=False)
        if isinstance(exc, anthropic.RateLimitError | anthropic.InternalServerError):
            return LLMCallError(detail, transient=True)
        return LLMCallError(detail, transient=exc.status_code >= 500)
    if isinstance(exc, anthropic.APITimeoutError):
        return LLMCallError(f"anthropic {name}: request timed out", transient=True)
    if isinstance(exc, anthropic.APIConnectionError):
        return LLMCallError(f"anthropic {name}: connection failed", transient=True)
    return LLMCallError(f"anthropic {name}", transient=False)


class AnthropicProvider:
    name = "anthropic"

    def __init__(
        self,
        api_key: str | None,
        *,
        client: Any | None = None,
        effort: str = "medium",
        refusal_fallback: bool = True,
    ) -> None:
        self._owns_client = client is None
        # `client` is injectable for tests; the real one retries transient errors twice.
        self._client: Any = (
            client
            if client is not None
            else anthropic.AsyncAnthropic(api_key=api_key, max_retries=2)
        )
        self.effort = effort
        self.refusal_fallback = refusal_fallback

    def __repr__(self) -> str:  # never show the client (it holds the key)
        return f"AnthropicProvider(effort={self.effort}, refusal_fallback={self.refusal_fallback})"

    def _system(self, system: str) -> list[dict[str, Any]]:
        return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]

    async def _create(self, params: dict[str, Any], timeout_s: float) -> tuple[Any, float]:
        client = self._client.with_options(timeout=timeout_s)
        started = time.perf_counter()
        try:
            if self.refusal_fallback and _supports_fallback(params["model"]):
                response = await client.beta.messages.create(
                    **params, betas=[FALLBACK_BETA], fallbacks="default"
                )
            else:
                response = await client.messages.create(**params)
        except anthropic.AnthropicError as exc:
            raise _map_error(exc) from exc
        return response, started

    async def complete_json(
        self,
        *,
        system: str,
        messages: Sequence[Message],
        schema: dict[str, Any],
        model: str,
        max_tokens: int,
        timeout_s: float,
    ) -> tuple[str, LLMUsage]:
        params: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": self._system(system),
            "messages": to_api_messages(messages),
            "output_config": {
                "format": {"type": "json_schema", "schema": strict_schema(schema)},
                "effort": self.effort,
            },
        }
        response, started = await self._create(params, timeout_s)
        _check_stop(response)
        return _text(response, ""), _usage(response, model, started)

    async def chat_tools(
        self,
        *,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec],
        model: str,
        max_tokens: int,
        timeout_s: float,
    ) -> ToolTurn:
        params: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": self._system(system),
            "messages": to_api_messages(messages),
            "output_config": {"effort": self.effort},
        }
        if tools:
            params["tools"] = [_tool_param(t) for t in tools]
            params["tool_choice"] = {"type": "auto"}
        response, started = await self._create(params, timeout_s)
        stop = _check_stop(response)
        content = list(response.content)
        calls = tuple(
            ToolCall(id=block.id, name=block.name, input=dict(block.input or {}))
            for block in content
            if getattr(block, "type", None) == "tool_use"
        )
        assistant = Message(
            role="assistant",
            text=_text(response, "\n"),
            tool_calls=calls,
            provider_payload=content,
        )
        return ToolTurn(
            assistant=assistant, stop_reason=stop, usage=_usage(response, model, started)
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.close()
