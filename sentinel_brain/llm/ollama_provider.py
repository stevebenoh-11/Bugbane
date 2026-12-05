"""Ollama provider (local models): POST /api/chat with `stream: false`.

Structured output uses Ollama's `format: <json schema>`; tool use uses its OpenAI-style
`tools: [{"type": "function", ...}]`. Ollama returns no tool-call ids, so ids are generated
(`call_<n>`) and tool results are sent back as `{"role": "tool", "tool_name": ...}`.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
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


def _to_ollama_messages(system: str, messages: Sequence[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    names: dict[str, str] = {}  # tool_call_id -> tool name (Ollama matches results by name)
    for msg in messages:
        if msg.role == "assistant":
            for call in msg.tool_calls:
                names[call.id] = call.name
            entry: dict[str, Any] = {"role": "assistant", "content": msg.text}
            if msg.tool_calls:
                entry["tool_calls"] = [
                    {"function": {"name": c.name, "arguments": c.input}} for c in msg.tool_calls
                ]
            out.append(entry)
            continue
        for result in msg.tool_results:
            content = f"ERROR: {result.content}" if result.is_error else result.content
            tool_msg: dict[str, Any] = {"role": "tool", "content": content}
            if result.tool_call_id in names:
                tool_msg["tool_name"] = names[result.tool_call_id]
            out.append(tool_msg)
        if msg.text or not msg.tool_results:
            out.append({"role": "user", "content": msg.text})
    return out


def _arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    return {}


class OllamaProvider:
    name = "ollama"

    def __init__(self, base_url: str, *, client: httpx.AsyncClient | None = None) -> None:
        self._owns_client = client is None
        self._client = client if client is not None else httpx.AsyncClient(base_url=base_url)
        self.base_url = base_url.rstrip("/")

    async def _chat(self, body: dict[str, Any], timeout_s: float) -> tuple[dict[str, Any], float]:
        started = time.perf_counter()
        try:
            resp = await self._client.post(
                f"{self.base_url}/api/chat", json=body, timeout=timeout_s
            )
        except httpx.TimeoutException as exc:
            raise LLMCallError("ollama: request timed out", transient=True) from exc
        except httpx.TransportError as exc:
            raise LLMCallError(f"ollama: {type(exc).__name__}", transient=True) from exc
        if resp.status_code >= 400:
            raise LLMCallError(
                f"ollama HTTP {resp.status_code}: {resp.text[:_ERROR_BODY_MAX]}",
                transient=resp.status_code >= 500,
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMCallError("ollama: response is not JSON", transient=False) from exc
        if not isinstance(data, dict) or not isinstance(data.get("message"), dict):
            raise LLMCallError("ollama: response has no message", transient=False)
        if data.get("done_reason") == "length":
            raise LLMCallError("ollama: output truncated (num_predict reached)", transient=False)
        return data, started

    @staticmethod
    def _usage(data: dict[str, Any], model: str, started: float) -> LLMUsage:
        return LLMUsage(
            model=str(data.get("model") or model),
            input_tokens=int(data.get("prompt_eval_count") or 0),
            output_tokens=int(data.get("eval_count") or 0),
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
        body = {
            "model": model,
            "messages": _to_ollama_messages(system, messages),
            "stream": False,
            "format": schema,
            "options": {"num_predict": max_tokens},
        }
        data, started = await self._chat(body, timeout_s)
        return str(data["message"].get("content") or ""), self._usage(data, model, started)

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
            "messages": _to_ollama_messages(system, messages),
            "stream": False,
            "options": {"num_predict": max_tokens},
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
        data, started = await self._chat(body, timeout_s)
        message: dict[str, Any] = data["message"]
        offset = sum(len(m.tool_calls) for m in messages if m.role == "assistant")
        calls: list[ToolCall] = []
        try:
            for raw in message.get("tool_calls") or []:
                fn = raw.get("function") or {}
                calls.append(
                    ToolCall(
                        id=f"call_{offset + len(calls)}",
                        name=str(fn.get("name", "")),
                        input=_arguments(fn.get("arguments")),
                    )
                )
        except (AttributeError, ValueError) as exc:
            raise LLMCallError("ollama: malformed tool call", transient=False) from exc
        assistant = Message(
            role="assistant",
            text=str(message.get("content") or ""),
            tool_calls=tuple(calls),
        )
        return ToolTurn(
            assistant=assistant,
            stop_reason="tool_use" if calls else "end_turn",
            usage=self._usage(data, model, started),
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
