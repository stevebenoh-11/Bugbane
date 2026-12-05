"""`LLMClient`: the `LLMGateway` agents call (BUILD_PLAN 8.10).

Wraps one provider with tier -> model selection, the circuit breaker, the cost meter and one
`LLMCallRecord` per attempted call. Before calling: provider missing ->
`LLMUnavailable("disabled")`, circuit open -> `LLMUnavailable("circuit_open")`, daily budget
spent -> `LLMUnavailable("budget_exceeded")`. A failed call feeds the breaker and is re-raised as
`LLMCallError`. Retries with backoff happen inside the provider (Anthropic SDK `max_retries=2`).

Runtime toggle (Phase 11, PUT /api/settings/llm, D-075): `use("none" | "broken" | "default")` swaps
the provider in place; agents keep the same client object. `broken` is a simulated outage: status
`down` (agents go straight to the deterministic fallback), calls that still arrive fail like an
outage. `default` restores the provider built from `LLM_PROVIDER`. Every switch closes the breaker.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Final, Literal, TypeVar

from sentinel_brain.llm.breaker import CircuitBreaker
from sentinel_brain.llm.broken_provider import BrokenProvider
from sentinel_brain.llm.cost import CostMeter
from sentinel_brain.llm.gateway import GatewayStatus, LLMCallRecord
from sentinel_brain.llm.provider import (
    LLMCallError,
    LLMProvider,
    LLMUnavailable,
    LLMUsage,
    Message,
    ModelTier,
    ToolSpec,
    ToolTurn,
)

log = logging.getLogger(__name__)

Recorder = Callable[[LLMCallRecord], Awaitable[None]]
T = TypeVar("T")
_ERROR_MAX = 500

LLMChoice = Literal["default", "none", "broken"]
LLM_CHOICES: Final[tuple[LLMChoice, ...]] = ("default", "none", "broken")
SIMULATED_OUTAGE: Final = "simulated_outage"


class LLMClient:
    def __init__(
        self,
        provider: LLMProvider | None,
        *,
        model_rca: str,
        model_fast: str,
        breaker: CircuitBreaker,
        meter: CostMeter,
        recorder: Recorder | None = None,
        disabled_reason: str = "disabled",
        rca_timeout_s: float = 60.0,
        tool_turn_timeout_s: float = 30.0,
        configured: str | None = None,
        outage: bool = False,
    ) -> None:
        """`configured`: the `LLM_PROVIDER` value (default: the provider's name, else `none`).
        `outage`: the provider is a simulated outage (`LLM_PROVIDER=broken`): status `down`."""
        self.provider = provider
        self.configured = configured or (provider.name if provider is not None else "none")
        self.outage = outage
        self.override: LLMChoice | None = None  # None = the configured provider
        self._configured_provider = provider
        self._configured_outage = outage
        self.model_rca = model_rca
        self.model_fast = model_fast
        self.breaker = breaker
        self.meter = meter
        self.recorder = recorder
        self.disabled_reason = disabled_reason
        # Suggested per-call timeouts from config/llm.yaml (callers pass them as `timeout_s`).
        self.rca_timeout_s = rca_timeout_s
        self.tool_turn_timeout_s = tool_turn_timeout_s

    def __repr__(self) -> str:
        provider = self.provider.name if self.provider is not None else "none"
        return f"LLMClient(provider={provider}, rca={self.model_rca}, status={self.status})"

    # ---------- LLMGateway ----------

    @property
    def degraded_reason(self) -> str | None:
        if self.provider is None:
            return self.disabled_reason
        if self.outage:
            return SIMULATED_OUTAGE
        if self.breaker.state == "open":
            return "circuit_open"
        if self.meter.over_budget:
            return "budget_exceeded"
        return None

    @property
    def status(self) -> GatewayStatus:
        if self.provider is None:
            return "disabled"
        if self.outage:
            return "down"
        return "degraded" if self.degraded_reason is not None else "ok"

    @property
    def active(self) -> str:
        """The provider in use now: anthropic | ollama | mock | broken | none."""
        return self.provider.name if self.provider is not None else "none"

    def use(self, choice: LLMChoice) -> None:
        """Swap the provider at runtime (PUT /api/settings/llm). `default` = the configured one.
        Closes the circuit breaker so the new provider starts with a clean slate."""
        if choice == "default":
            self.provider, self.outage = self._configured_provider, self._configured_outage
            self.override = None
        elif choice == "none":
            self.provider, self.outage = None, False
            self.override = "none"
        elif choice == "broken":
            self.provider, self.outage = BrokenProvider(), True
            self.override = "broken"
        else:
            raise ValueError(f"unknown LLM choice {choice!r}; allowed: {', '.join(LLM_CHOICES)}")
        self.breaker.record_success()
        log.warning(
            "LLM provider switched at runtime: %s (configured %s, status %s)",
            self.active,
            self.configured,
            self.status,
        )

    def model_for(self, tier: ModelTier) -> str:
        return self.model_fast if tier == "fast" else self.model_rca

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
        provider = self._admit()
        model = self.model_for(tier)
        (text, usage), latency_ms = await self._run(
            agent,
            incident_id,
            prompt_version,
            model,
            lambda: provider.complete_json(
                system=system,
                messages=messages,
                schema=schema,
                model=model,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
            ),
            lambda result: result[1],
        )
        cost = await self._settle(agent, incident_id, prompt_version, usage, latency_ms)
        return text, usage, cost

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
        provider = self._admit()
        model = self.model_for(tier)
        turn, latency_ms = await self._run(
            agent,
            incident_id,
            prompt_version,
            model,
            lambda: provider.chat_tools(
                system=system,
                messages=messages,
                tools=tools,
                model=model,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
            ),
            lambda result: result.usage,
        )
        cost = await self._settle(agent, incident_id, prompt_version, turn.usage, latency_ms)
        return turn, cost

    async def aclose(self) -> None:
        if self._configured_provider is not None:
            await self._configured_provider.aclose()
        if self.provider is not None and self.provider is not self._configured_provider:
            await self.provider.aclose()

    # ---------- internals ----------

    def _admit(self) -> LLMProvider:
        """Raise LLMUnavailable unless a call may go out now (claims a half-open trial slot)."""
        if self.provider is None:
            raise LLMUnavailable(self.disabled_reason)
        if self.breaker.state == "open":
            raise LLMUnavailable("circuit_open")
        if self.meter.over_budget:
            raise LLMUnavailable("budget_exceeded")
        if not self.breaker.allow():  # half-open with its single trial already in flight
            raise LLMUnavailable("circuit_open")
        return self.provider

    async def _run(
        self,
        agent: str,
        incident_id: int | None,
        prompt_version: str,
        model: str,
        call: Callable[[], Awaitable[T]],
        usage_of: Callable[[T], LLMUsage],
    ) -> tuple[T, float]:
        """Await `call`; returns (result, wall latency in ms, SDK retries included)."""
        started = time.perf_counter()
        try:
            result = await call()
            usage_of(result)  # a malformed result counts as a failed call
        except Exception as exc:
            err = (
                exc
                if isinstance(exc, LLMCallError)
                else LLMCallError(f"provider error: {type(exc).__name__}", transient=False)
            )
            self.breaker.record_failure()
            if self.breaker.state == "open":
                log.warning("LLM circuit open after %d failures", self.breaker.consecutive_failures)
            await self._record(
                LLMCallRecord(
                    agent=agent,
                    incident_id=incident_id,
                    model=model,
                    prompt_version=prompt_version,
                    input_tokens=0,
                    output_tokens=0,
                    cost_usd=0.0,
                    latency_ms=(time.perf_counter() - started) * 1000.0,
                    ok=False,
                    error=str(err)[:_ERROR_MAX],
                )
            )
            if err is exc:
                raise
            raise err from exc
        self.breaker.record_success()
        return result, (time.perf_counter() - started) * 1000.0

    async def _settle(
        self,
        agent: str,
        incident_id: int | None,
        prompt_version: str,
        usage: LLMUsage,
        latency_ms: float,
    ) -> float:
        cost = self.meter.cost(usage)
        self.meter.add(incident_id, cost)
        await self._record(
            LLMCallRecord(
                agent=agent,
                incident_id=incident_id,
                model=usage.model,
                prompt_version=prompt_version,
                # every prompt token, cached or not (the record has no separate cache columns)
                input_tokens=usage.input_tokens
                + usage.cache_read_tokens
                + usage.cache_write_tokens,
                output_tokens=usage.output_tokens,
                cost_usd=cost,
                latency_ms=latency_ms,
                ok=True,
            )
        )
        return cost

    async def _record(self, record: LLMCallRecord) -> None:
        if self.recorder is None:
            return
        try:
            await self.recorder(record)
        except Exception as exc:  # recording must never break RCA
            log.warning("LLM call recorder failed: %s: %s", type(exc).__name__, exc)
