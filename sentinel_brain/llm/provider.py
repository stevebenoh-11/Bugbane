"""LLM provider contract (BUILD_PLAN 8.10).

Provider-neutral message and tool types, the `LLMProvider` protocol every backend implements
(Anthropic, Gemini, Groq, Ollama, Mock, Broken) and the error hierarchy the agents rely on:

- `LLMUnavailable`  : no call was made (provider `none`, circuit open, daily budget spent).
- `LLMCallError`    : the call failed (network, 5xx, timeout, refusal, max_tokens); `transient`
                      tells the circuit breaker / retry logic whether it is worth retrying.
- `LLMSchemaError`  : the call succeeded but the text is not valid for the requested schema
                      (raised by callers that validate, e.g. the Diagnoser's repair path).

Any `LLMError` reaching an agent means "use the deterministic path" (degraded mode).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Role = Literal["user", "assistant"]
ModelTier = Literal["rca", "fast"]


@dataclass(frozen=True, slots=True)
class LLMUsage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    latency_ms: float = 0.0

    @property
    def total_tokens(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
        )


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A read-only tool offered to the model. `input_schema` is a JSON-schema object."""

    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    input: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolResult:
    tool_call_id: str
    content: str  # already sanitized + wrapped as untrusted telemetry by the caller
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class Message:
    """One conversation turn.

    `provider_payload` carries the provider's raw assistant content (e.g. Anthropic content blocks,
    including thinking blocks) so it can be sent back unchanged on the next request. Providers set
    it on the assistant message they return in `ToolTurn.assistant`; callers never build it.
    """

    role: Role
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_results: tuple[ToolResult, ...] = ()
    provider_payload: Any = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class ToolTurn:
    """Result of one `chat_tools` round."""

    assistant: Message  # append this to the transcript as-is
    stop_reason: str  # end_turn | tool_use | max_tokens | refusal | ...
    usage: LLMUsage

    @property
    def tool_calls(self) -> tuple[ToolCall, ...]:
        return self.assistant.tool_calls

    @property
    def text(self) -> str:
        return self.assistant.text


class LLMError(Exception):
    """Base class: any LLM failure. Agents catch this and fall back."""


class LLMUnavailable(LLMError):
    """No call was attempted. `reason`: disabled | circuit_open | budget_exceeded."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"LLM unavailable: {reason}")
        self.reason = reason


class LLMCallError(LLMError):
    def __init__(self, message: str, *, transient: bool) -> None:
        super().__init__(message)
        self.transient = transient


class LLMSchemaError(LLMError):
    def __init__(self, message: str, raw: str) -> None:
        super().__init__(message)
        self.raw = raw


class LLMProvider(Protocol):
    """One backend. Implementations do no retry/breaker/cost logic: `LLMClient` adds that."""

    name: str  # anthropic | gemini | groq | ollama | mock | broken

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
        """Ask for one JSON object matching `schema`; return the raw text (caller validates)."""
        ...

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
        """One model turn with tools available (tool choice `auto`)."""
        ...

    async def aclose(self) -> None: ...
