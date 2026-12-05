"""What agents call: `LLMGateway` (implemented by `llm.client.LLMClient`).

The gateway wraps one `LLMProvider` with model selection (tier -> model from settings), the
circuit breaker (3 consecutive failures -> open 60 s), the cost meter (per-incident and daily
totals, `LLM_DAILY_BUDGET_USD`), and an `llm_calls` record per call. It raises `LLMUnavailable`
without calling the provider when disabled / circuit open / over budget.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from sentinel_brain.llm.provider import LLMUsage, Message, ModelTier, ToolSpec, ToolTurn

# `down`: simulated provider outage (LLM_PROVIDER=broken or PUT /api/settings/llm, Phase 11).
GatewayStatus = Literal["ok", "disabled", "degraded", "down"]


@dataclass(frozen=True, slots=True)
class LLMCallRecord:
    """One row of `llm_calls` (also feeds incident tokens_used / llm_cost_usd)."""

    agent: str
    incident_id: int | None
    model: str
    prompt_version: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_ms: float
    ok: bool
    error: str | None = None


class LLMGateway(Protocol):
    @property
    def status(self) -> GatewayStatus:
        """`disabled` (provider none), `down` (simulated outage), `degraded` (circuit open or
        budget spent), else `ok`."""
        ...

    @property
    def degraded_reason(self) -> str | None:
        """disabled | simulated_outage | circuit_open | budget_exceeded | None."""
        ...

    def model_for(self, tier: ModelTier) -> str: ...

    async def complete_json(
        self,
        *,
        agent: str,
        incident_id: int | None,
        prompt_version: str,
        system: str,
        messages: Sequence[Message],
        schema: dict[str, Any],
        tier: ModelTier = "rca",
        max_tokens: int = 4096,
        timeout_s: float = 60.0,
    ) -> tuple[str, LLMUsage, float]:
        """Return (raw JSON text, usage, cost_usd). Raises LLMError."""
        ...

    async def chat_tools(
        self,
        *,
        agent: str,
        incident_id: int | None,
        prompt_version: str,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec],
        tier: ModelTier = "rca",
        max_tokens: int = 4096,
        timeout_s: float = 60.0,
    ) -> tuple[ToolTurn, float]:
        """Return (turn, cost_usd). Raises LLMError."""
        ...
