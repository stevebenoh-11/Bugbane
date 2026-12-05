"""LLM cost accounting (BUILD_PLAN 8.10): price table, per-incident and daily totals, budget.

Prices are USD per million tokens and live in `config/llm.yaml` (`prices:`). A model missing from
the table is priced like the most expensive configured model, so a budget never under-counts
(providers whose models are free, e.g. local Ollama, pass an explicit `unknown` price instead).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml

from sentinel_brain.llm.provider import LLMUsage

_PER = 1_000_000


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """USD per million tokens."""

    input: float
    output: float
    cache_read: float
    cache_write: float

    def __post_init__(self) -> None:
        for name in ("input", "output", "cache_read", "cache_write"):
            value = getattr(self, name)
            if not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"price {name} must be a finite number >= 0, got {value!r}")

    @property
    def weight(self) -> float:
        return self.input + self.output + self.cache_read + self.cache_write


# Same numbers as config/llm.yaml; used when the file is missing.
DEFAULT_PRICES: dict[str, ModelPrice] = {
    "claude-sonnet-5-5": ModelPrice(2.00, 10.00, 0.10, 2.50),
    "claude-haiku-5-5": ModelPrice(0.10, 0.50, 0.01, 0.125),
    "claude-opus-5-5": ModelPrice(4.00, 20.00, 0.20, 5.00),
    "claude-sonnet-5": ModelPrice(2.00, 10.00, 0.20, 2.50),
    # ESTIMATE (D-090): Gemini 3.8 Flash at its standard rate (the 50 % introductory price ends
    # 2026-12-31), so the budget never under-counts. Implicit caching: no cache-write charge.
    "gemini-3.8-flash": ModelPrice(1.50, 7.50, 0.15, 0.0),
    # ESTIMATE (D-091): Groq on-demand rates for GPT-OSS (third-party trackers, 2026-12-05);
    # cached input at half price, no cache-write charge.
    "openai/gpt-oss-120b": ModelPrice(0.15, 0.60, 0.075, 0.0),
    "openai/gpt-oss-20b": ModelPrice(0.075, 0.30, 0.0375, 0.0),
}


class PriceTable:
    def __init__(
        self, prices: Mapping[str, ModelPrice], *, unknown: ModelPrice | None = None
    ) -> None:
        self._prices = dict(prices)
        if unknown is None:
            unknown = max(
                self._prices.values(),
                key=lambda p: p.weight,
                default=DEFAULT_PRICES["claude-opus-5-5"],
            )
        self.unknown = unknown

    @classmethod
    def from_mapping(
        cls, raw: Mapping[str, Any], *, unknown: ModelPrice | None = None
    ) -> PriceTable:
        prices: dict[str, ModelPrice] = {}
        for model, entry in raw.items():
            if not isinstance(entry, Mapping):
                raise ValueError(f"prices.{model} must be a mapping")
            try:
                prices[str(model)] = ModelPrice(
                    input=entry["input"],
                    output=entry["output"],
                    cache_read=entry["cache_read"],
                    cache_write=entry["cache_write"],
                )
            except KeyError as exc:
                raise ValueError(f"prices.{model} is missing {exc.args[0]!r}") from exc
        return cls(prices, unknown=unknown)

    @classmethod
    def load(cls, path: Path) -> PriceTable:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        prices = raw.get("prices") if isinstance(raw, dict) else None
        if not isinstance(prices, dict):
            raise ValueError(f"{path}: 'prices' must be a mapping")
        return cls.from_mapping(prices)

    @property
    def models(self) -> tuple[str, ...]:
        return tuple(self._prices)

    def price(self, model: str) -> ModelPrice:
        return self._prices.get(model, self.unknown)

    def cost(self, usage: LLMUsage) -> float:
        p = self.price(usage.model)
        return (
            usage.input_tokens * p.input
            + usage.output_tokens * p.output
            + usage.cache_read_tokens * p.cache_read
            + usage.cache_write_tokens * p.cache_write
        ) / _PER


def _utc_now() -> datetime:
    return datetime.now(UTC)


class CostMeter:
    """Spend so far: per incident (kept for the process lifetime) and today (resets at UTC 00:00).

    `daily_budget_usd == 0` means no LLM spend is allowed at all.
    """

    def __init__(
        self,
        prices: PriceTable,
        daily_budget_usd: float,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if daily_budget_usd < 0:
            raise ValueError("daily_budget_usd must be >= 0")
        self.prices = prices
        self.daily_budget_usd = daily_budget_usd
        self._clock = clock
        self._day: date = self._today()
        self._today_total = 0.0
        self._incidents: dict[int, float] = {}

    def _today(self) -> date:
        return self._clock().astimezone(UTC).date()

    def _roll(self) -> None:
        today = self._today()
        if today != self._day:
            self._day = today
            self._today_total = 0.0

    def cost(self, usage: LLMUsage) -> float:
        return self.prices.cost(usage)

    def add(self, incident_id: int | None, cost: float) -> None:
        self._roll()
        self._today_total += cost
        if incident_id is not None:
            self._incidents[incident_id] = self._incidents.get(incident_id, 0.0) + cost

    def incident_total(self, incident_id: int) -> float:
        return self._incidents.get(incident_id, 0.0)

    @property
    def today_total(self) -> float:
        self._roll()
        return self._today_total

    @property
    def over_budget(self) -> bool:
        if self.daily_budget_usd <= 0:
            return True
        return self.today_total >= self.daily_budget_usd
