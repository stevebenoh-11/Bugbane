"""Brain configuration from environment variables. Secrets are never logged or given defaults."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"  # /app/config in the container
DEFAULT_SERVICES_PATH = CONFIG_DIR / "services.yaml"
DEFAULT_DETECTION_PATH = CONFIG_DIR / "detection.yaml"
DEFAULT_LLM_CONFIG_PATH = CONFIG_DIR / "llm.yaml"
LLM_PROVIDERS = ("anthropic", "ollama", "mock", "none", "broken")


class SettingsError(ValueError):
    """A required variable is missing or malformed."""


def _bool(value: str) -> bool:
    lowered = value.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off", ""}:
        return False
    raise SettingsError(f"not a boolean: {value!r}")


def docker_base_url(docker_host: str) -> str:
    """`tcp://docker-socket-proxy:2375` -> `http://docker-socket-proxy:2375` (httpx base URL)."""
    if docker_host.startswith("tcp://"):
        return "http://" + docker_host.removeprefix("tcp://")
    if docker_host.startswith(("http://", "https://")):
        return docker_host
    raise SettingsError(f"DOCKER_HOST must be tcp:// or http(s)://, got {docker_host!r}")


@dataclass(frozen=True, slots=True)
class BrainSettings:
    db_url: str | None
    prometheus_url: str
    docker_url: str
    services_path: Path
    detection_path: Path = DEFAULT_DETECTION_PATH
    collectors_enabled: bool = True
    sample_interval_s: float = 5.0
    retention_s: int = 1800
    rate_window: str = "20s"
    log_level: str = "INFO"
    # LLM layer (BUILD_PLAN 8.10, D-017). Models come from .env, never hardcoded in agents.
    llm_provider: str = "none"  # anthropic | ollama | mock | none | broken
    anthropic_api_key: str | None = None  # secret: never logged, never repr'd
    llm_model_rca: str = "claude-sonnet-5-5"
    llm_model_fast: str = "claude-haiku-5-5"
    ollama_base_url: str = "http://host.docker.internal:11434"
    llm_daily_budget_usd: float = 5.0
    llm_config_path: Path = DEFAULT_LLM_CONFIG_PATH  # price table, timeouts, budgets
    llm_fixtures_dir: Path | None = None  # MockProvider fixtures (LLM_FIXTURES_DIR)

    def __repr__(self) -> str:  # keep the API key out of logs and tracebacks
        key = "set" if self.anthropic_api_key else "unset"
        return (
            f"BrainSettings(db={'set' if self.db_url else 'unset'}, llm={self.llm_provider}, "
            f"rca_model={self.llm_model_rca}, anthropic_api_key={key})"
        )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> BrainSettings:
        e = os.environ if env is None else env
        interval = float(e.get("SAMPLE_INTERVAL_S", "5"))
        if interval <= 0:
            raise SettingsError("SAMPLE_INTERVAL_S must be > 0")
        provider = e.get("LLM_PROVIDER", "none").strip().lower() or "none"
        if provider not in LLM_PROVIDERS:
            raise SettingsError(f"LLM_PROVIDER must be one of {LLM_PROVIDERS}, got {provider!r}")
        budget = float(e.get("LLM_DAILY_BUDGET_USD", "5") or "5")
        if budget < 0:
            raise SettingsError("LLM_DAILY_BUDGET_USD must be >= 0")
        fixtures = e.get("LLM_FIXTURES_DIR") or None
        return cls(
            db_url=e.get("SENTINEL_DB_URL") or None,
            prometheus_url=e.get("PROMETHEUS_URL", "http://prometheus:9090").rstrip("/"),
            docker_url=docker_base_url(e.get("DOCKER_HOST", "tcp://docker-socket-proxy:2375")),
            services_path=Path(e.get("SERVICES_CONFIG", str(DEFAULT_SERVICES_PATH))),
            detection_path=Path(e.get("DETECTION_CONFIG", str(DEFAULT_DETECTION_PATH))),
            collectors_enabled=_bool(e.get("COLLECTORS_ENABLED", "true")),
            sample_interval_s=interval,
            retention_s=int(e.get("TELEMETRY_RETENTION_S", "1800")),
            rate_window=e.get("PROM_RATE_WINDOW", "20s"),
            log_level=e.get("LOG_LEVEL", "INFO"),
            llm_provider=provider,
            anthropic_api_key=e.get("ANTHROPIC_API_KEY") or None,
            llm_model_rca=e.get("LLM_MODEL_RCA") or "claude-sonnet-5-5",
            llm_model_fast=e.get("LLM_MODEL_FAST") or "claude-haiku-5-5",
            ollama_base_url=(
                e.get("OLLAMA_BASE_URL") or "http://host.docker.internal:11434"
            ).rstrip("/"),
            llm_daily_budget_usd=budget,
            llm_config_path=Path(e.get("LLM_CONFIG", str(DEFAULT_LLM_CONFIG_PATH))),
            llm_fixtures_dir=Path(fixtures) if fixtures else None,
        )
