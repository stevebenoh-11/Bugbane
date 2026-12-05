"""Providers that speak the OpenAI chat-completions wire format (Gemini, Groq; D-090, D-091).

POST `{base_url}/chat/completions` with `Authorization: Bearer <key>`, plain httpx (no SDK). The key
lives only in the request header: never logged, never in an error message or a URL.

- Structured output: `response_format: {"type": "json_schema", ...}`; an HTTP 400 that names the
  schema / response format is re-sent once as `{"type": "json_object"}`. Either way the caller
  validates the text and repairs once (Diagnoser), then falls back to the deterministic RCA.
- Tools: OpenAI-style `tools` / `tool_calls`; arguments arrive as a JSON string. Missing call ids
  are generated (`call_<n>`). Each returned call is sent back verbatim on the next turn (Gemini 3
  thought signatures live in `extra_content`; harmless elsewhere).
- Retries: 429 / 500 / 502 / 503 / 504 and transport errors are retried twice with backoff inside
  the call. A timeout is not retried: it is a transient `LLMCallError` at once, so the gateway's
  breaker and the agents' fallback take over.
- `reasoning_effort` (config/llm.yaml, per provider) bounds a reasoning model's thinking; a 400
  rejecting the parameter drops it for good.
- Usage: `prompt_tokens` minus cached tokens is input, cached tokens are cache reads, output is
  `max(completion_tokens, total_tokens - prompt_tokens)` so thinking tokens are always billed.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import httpx

from sentinel_brain.llm.provider import (
    LLMCallError,
    LLMUsage,
    Message,
    ToolCall,
    ToolSpec,
    ToolTurn,
)

_ERROR_BODY_MAX = 200
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
_BACKOFF_S = (0.5, 1.5)

Sleep = Callable[[float], Awaitable[None]]


def _to_openai_messages(system: str, messages: Sequence[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for msg in messages:
        if msg.role == "assistant":
            entry: dict[str, Any] = {"role": "assistant", "content": msg.text or None}
            if msg.tool_calls:
                raw = msg.provider_payload if isinstance(msg.provider_payload, list) else []
                entry["tool_calls"] = [
                    _echo_call(c, raw[i] if i < len(raw) else None)
                    for i, c in enumerate(msg.tool_calls)
                ]
            out.append(entry)
            continue
        for result in msg.tool_results:
            content = f"ERROR: {result.content}" if result.is_error else result.content
            out.append({"role": "tool", "tool_call_id": result.tool_call_id, "content": content})
        if msg.text or not msg.tool_results:
            out.append({"role": "user", "content": msg.text})
    return out


def _echo_call(call: ToolCall, raw: Any) -> dict[str, Any]:
    """A tool call as sent back on the next turn. Gemini 3 models attach a thought signature
    (`extra_content.google.thought_signature`) to each call and reject the next request with HTTP
    400 if it is missing, so the call Gemini returned is echoed verbatim; only the id is set to
    ours, because a missing id was generated and the tool result refers to that one."""
    if isinstance(raw, dict) and isinstance(raw.get("function"), dict):
        echoed = dict(raw)
        echoed["id"] = call.id
        echoed.setdefault("type", "function")
        return echoed
    return {
        "id": call.id,
        "type": "function",
        "function": {"name": call.name, "arguments": json.dumps(call.input)},
    }


def _arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    return {}


class _SchemaRejected(LLMCallError):
    """HTTP 400 naming the schema or response format: retry with plain JSON mode."""


class _EffortRejected(LLMCallError):
    """HTTP 400 naming reasoning_effort / thinking: retry once without it."""


REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high")


def _schema_rejected(status: int, body: str) -> bool:
    text = body.lower()
    return status == 400 and ("schema" in text or "response_format" in text)


class OpenAICompatProvider:
    """Shared by every OpenAI-compatible backend; subclasses set `name` and `default_base_url`."""

    name = "openai-compat"
    default_base_url = ""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str | None = None,
        client: httpx.AsyncClient | None = None,
        sleep: Sleep = asyncio.sleep,
        reasoning_effort: str | None = "low",
    ) -> None:
        """`reasoning_effort`: how long a reasoning model thinks before answering (config/llm.yaml
        `<provider>.reasoning_effort`). `low` keeps one Investigator turn inside its 30 s budget;
        None sends nothing (the model's default). A 400 rejecting it drops it for good."""
        if not api_key:
            raise ValueError(f"{type(self).__name__} needs an API key")
        self._owns_client = client is None
        self._client = client if client is not None else httpx.AsyncClient()
        self._url = (base_url or self.default_base_url).rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        self._sleep = sleep
        if reasoning_effort is not None and reasoning_effort not in REASONING_EFFORTS:
            raise ValueError(f"reasoning_effort must be one of {REASONING_EFFORTS}")
        self._effort = reasoning_effort

    def __repr__(self) -> str:  # never shows the key
        return f"{type(self).__name__}(url={self._url!r})"

    async def _post(self, body: dict[str, Any], timeout_s: float) -> httpx.Response:
        attempt = 0
        while True:
            try:
                resp = await self._client.post(
                    self._url, json=body, headers=self._headers, timeout=timeout_s
                )
            except httpx.TimeoutException as exc:
                raise LLMCallError(f"{self.name}: request timed out", transient=True) from exc
            except httpx.TransportError as exc:
                if attempt < len(_BACKOFF_S):
                    await self._sleep(_BACKOFF_S[attempt])
                    attempt += 1
                    continue
                raise LLMCallError(f"{self.name}: {type(exc).__name__}", transient=True) from exc
            if resp.status_code in _RETRY_STATUS and attempt < len(_BACKOFF_S):
                await self._sleep(_BACKOFF_S[attempt])
                attempt += 1
                continue
            return resp

    async def _chat(
        self, body: dict[str, Any], timeout_s: float
    ) -> tuple[dict[str, Any], dict[str, Any], float]:
        """Send one completion; return (response, first choice, start time)."""
        started = time.perf_counter()
        resp = await self._post(body, timeout_s)
        if resp.status_code >= 400:
            low = resp.text.lower()
            if (
                resp.status_code == 400
                and "reasoning_effort" in body
                and ("reasoning" in low or "thinking" in low)
            ):
                raise _EffortRejected(
                    f"{self.name} HTTP 400: {resp.text[:_ERROR_BODY_MAX]}", transient=False
                )
            if _schema_rejected(resp.status_code, resp.text):
                raise _SchemaRejected(
                    f"{self.name} HTTP 400: {resp.text[:_ERROR_BODY_MAX]}", transient=False
                )
            raise LLMCallError(
                f"{self.name} HTTP {resp.status_code}: {resp.text[:_ERROR_BODY_MAX]}",
                transient=resp.status_code in _RETRY_STATUS,
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMCallError(f"{self.name}: response is not JSON", transient=False) from exc
        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise LLMCallError(f"{self.name}: response has no choices", transient=False)
        choice: dict[str, Any] = choices[0]
        if not isinstance(choice.get("message"), dict):
            raise LLMCallError(f"{self.name}: response has no message", transient=False)
        finish = choice.get("finish_reason")
        if finish == "length":
            raise LLMCallError(
                f"{self.name}: output truncated (max_tokens reached)", transient=False
            )
        if finish == "content_filter":
            raise LLMCallError(f"{self.name}: response blocked by safety filter", transient=False)
        return data, choice, started

    async def _send(
        self, body: dict[str, Any], timeout_s: float
    ) -> tuple[dict[str, Any], dict[str, Any], float]:
        """`_chat` with the configured reasoning effort; if Gemini rejects the parameter, it is
        dropped for this and every later call (logged once by the caller's error path)."""
        if self._effort is not None:
            body["reasoning_effort"] = self._effort
        try:
            return await self._chat(body, timeout_s)
        except _EffortRejected:
            self._effort = None
            body.pop("reasoning_effort", None)
            return await self._chat(body, timeout_s)

    @staticmethod
    def _usage(data: dict[str, Any], model: str, started: float) -> LLMUsage:
        raw = data.get("usage")
        u: dict[str, Any] = raw if isinstance(raw, dict) else {}
        details = u.get("prompt_tokens_details")
        cached = int((details or {}).get("cached_tokens") or 0) if isinstance(details, dict) else 0
        prompt = int(u.get("prompt_tokens") or 0)
        completion = int(u.get("completion_tokens") or 0)
        total = int(u.get("total_tokens") or 0)
        # Thinking tokens are billed as output; some responses count them only in the total.
        output = max(completion, total - prompt)
        return LLMUsage(
            model=str(data.get("model") or model),
            input_tokens=max(prompt - cached, 0),
            output_tokens=output,
            cache_read_tokens=cached,
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )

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
        body: dict[str, Any] = {
            "model": model,
            "messages": _to_openai_messages(system, messages),
            "max_tokens": max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": schema},
            },
        }
        try:
            data, choice, started = await self._send(body, timeout_s)
        except _SchemaRejected:
            body["response_format"] = {"type": "json_object"}
            data, choice, started = await self._send(body, timeout_s)
        return str(choice["message"].get("content") or ""), self._usage(data, model, started)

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
        body: dict[str, Any] = {
            "model": model,
            "messages": _to_openai_messages(system, messages),
            "max_tokens": max_tokens,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
                for t in tools
            ]
            body["tool_choice"] = "auto"
        data, choice, started = await self._send(body, timeout_s)
        message: dict[str, Any] = choice["message"]
        offset = sum(len(m.tool_calls) for m in messages if m.role == "assistant")
        calls: list[ToolCall] = []
        try:
            for raw in message.get("tool_calls") or []:
                fn = raw.get("function") or {}
                call_id = raw.get("id") or f"call_{offset + len(calls)}"
                calls.append(
                    ToolCall(
                        id=str(call_id),
                        name=str(fn.get("name", "")),
                        input=_arguments(fn.get("arguments")),
                    )
                )
        except (AttributeError, ValueError) as exc:
            raise LLMCallError(f"{self.name}: malformed tool call", transient=False) from exc
        assistant = Message(
            role="assistant",
            text=str(message.get("content") or ""),
            tool_calls=tuple(calls),
            # Raw calls (with Gemini's thought signatures) for the next request, see _echo_call.
            provider_payload=list(message.get("tool_calls") or []) or None,
        )
        return ToolTurn(
            assistant=assistant,
            stop_reason="tool_use" if calls else "end_turn",
            usage=self._usage(data, model, started),
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
