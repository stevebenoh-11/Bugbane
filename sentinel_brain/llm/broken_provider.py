"""LLM_PROVIDER=broken: every call fails like an outage (circuit breaker / degraded-mode demo)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sentinel_brain.llm.provider import LLMCallError, LLMUsage, Message, ToolSpec, ToolTurn

OUTAGE = "simulated provider outage"


class BrokenProvider:
    name = "broken"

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
        raise LLMCallError(OUTAGE, transient=True)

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
        raise LLMCallError(OUTAGE, transient=True)

    async def aclose(self) -> None:
        return None
