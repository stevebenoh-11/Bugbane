"""Build the `LLMClient` gateway from settings (.env) + `config/llm.yaml`.

LLM_PROVIDER: none -> no provider (status `disabled`); anthropic -> AnthropicProvider (no
ANTHROPIC_API_KEY -> warning, treated as `none`); ollama -> OllamaProvider (unlisted local models
cost 0); mock -> MockProvider (fixtures in `sentinel_brain/llm/fixtures` or LLM_FIXTURES_DIR);
broken -> BrokenProvider (every call fails: circuit-breaker / degraded-mode demo; status `down`).
The provider can be swapped at runtime with `LLMClient.use` (PUT /api/settings/llm, Phase 11).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from sentinel_brain.llm.anthropic_provider import AnthropicProvider
from sentinel_brain.llm.breaker import CircuitBreaker
from sentinel_brain.llm.broken_provider import BrokenProvider
from sentinel_brain.llm.client import LLMClient, Recorder
from sentinel_brain.llm.cost import DEFAULT_PRICES, CostMeter, ModelPrice, PriceTable
from sentinel_brain.llm.mock_provider import DEFAULT_FIXTURES_DIR, MockProvider
from sentinel_brain.llm.ollama_provider import OllamaProvider
from sentinel_brain.llm.provider import LLMProvider
from sentinel_brain.settings import BrainSettings

log = logging.getLogger(__name__)

EFFORTS = ("low", "medium", "high", "xhigh", "max")
FREE = ModelPrice(0.0, 0.0, 0.0, 0.0)


@dataclass(frozen=True, slots=True)
class LLMConfig:
    """`config/llm.yaml` (defaults = the shipped file)."""

    prices: PriceTable = field(default_factory=lambda: PriceTable(DEFAULT_PRICES))
    effort: str = "medium"
    refusal_fallback: bool = True
    rca_timeout_s: float = 60.0
    tool_turn_timeout_s: float = 30.0
    failure_threshold: int = 3
    open_s: float = 60.0


def _section(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key) or {}
    if not isinstance(value, dict):
        raise ValueError(f"llm config: '{key}' must be a mapping")
    return value


def parse_llm_config(raw: Any) -> LLMConfig:
    if raw is None:
        return LLMConfig()
    if not isinstance(raw, dict):
        raise ValueError("llm config must be a mapping")
    base = LLMConfig()
    prices = PriceTable.from_mapping(_section(raw, "prices")) if raw.get("prices") else base.prices
    effort = str(raw.get("effort", base.effort))
    if effort not in EFFORTS:
        raise ValueError(f"llm config: effort must be one of {EFFORTS}, got {effort!r}")
    timeouts = _section(raw, "timeouts")
    circuit = _section(raw, "circuit")
    cfg = LLMConfig(
        prices=prices,
        effort=effort,
        refusal_fallback=bool(raw.get("refusal_fallback", base.refusal_fallback)),
        rca_timeout_s=float(timeouts.get("rca_timeout_s", base.rca_timeout_s)),
        tool_turn_timeout_s=float(timeouts.get("tool_turn_timeout_s", base.tool_turn_timeout_s)),
        failure_threshold=int(circuit.get("failure_threshold", base.failure_threshold)),
        open_s=float(circuit.get("open_s", base.open_s)),
    )
    if cfg.rca_timeout_s <= 0 or cfg.tool_turn_timeout_s <= 0:
        raise ValueError("llm config: timeouts must be > 0")
    return cfg


def load_llm_config(path: Path) -> LLMConfig:
    """Read `path`; a missing file means built-in defaults (same values as the shipped yaml)."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        log.warning("LLM config %s not found; using built-in defaults", path)
        return LLMConfig()
    return parse_llm_config(yaml.safe_load(text))


def _provider(settings: BrainSettings, cfg: LLMConfig) -> LLMProvider | None:
    kind = settings.llm_provider
    if kind == "none":
        return None
    if kind == "anthropic":
        if not settings.anthropic_api_key:
            log.warning(
                "LLM_PROVIDER=anthropic but ANTHROPIC_API_KEY is not set; LLM disabled "
                "(deterministic RCA only)"
            )
            return None
        return AnthropicProvider(
            settings.anthropic_api_key, effort=cfg.effort, refusal_fallback=cfg.refusal_fallback
        )
    if kind == "ollama":
        if settings.llm_model_rca.startswith("claude-"):
            log.warning(
                "LLM_PROVIDER=ollama with LLM_MODEL_RCA=%s; set LLM_MODEL_RCA/LLM_MODEL_FAST to "
                "local Ollama model names",
                settings.llm_model_rca,
            )
        return OllamaProvider(settings.ollama_base_url)
    if kind == "mock":
        return MockProvider(settings.llm_fixtures_dir or DEFAULT_FIXTURES_DIR)
    if kind == "broken":
        return BrokenProvider()
    raise ValueError(f"unknown LLM provider {kind!r}")


def build_gateway(settings: BrainSettings, recorder: Recorder | None = None) -> LLMClient:
    cfg = load_llm_config(settings.llm_config_path)
    prices = cfg.prices
    if settings.llm_provider == "ollama":  # local models: anything not listed is free
        prices = PriceTable({m: prices.price(m) for m in prices.models}, unknown=FREE)
    provider = _provider(settings, cfg)
    client = LLMClient(
        provider,
        model_rca=settings.llm_model_rca,
        model_fast=settings.llm_model_fast,
        breaker=CircuitBreaker(failure_threshold=cfg.failure_threshold, open_s=cfg.open_s),
        meter=CostMeter(prices, daily_budget_usd=settings.llm_daily_budget_usd),
        recorder=recorder,
        disabled_reason="disabled",
        rca_timeout_s=cfg.rca_timeout_s,
        tool_turn_timeout_s=cfg.tool_turn_timeout_s,
        configured=settings.llm_provider,
        outage=settings.llm_provider == "broken",
    )
    log.info(
        "LLM gateway: provider=%s rca_model=%s fast_model=%s status=%s",
        provider.name if provider is not None else "none",
        settings.llm_model_rca,
        settings.llm_model_fast,
        client.status,
    )
    return client
