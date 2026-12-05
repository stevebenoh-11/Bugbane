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
DEFAULT_POLICY_PATH = CONFIG_DIR / "policy.yaml"
# Phase 10: `make eval` writes latest.json here (/app/eval/results in the container, mounted ro).
DEFAULT_EVAL_RESULTS_PATH = CONFIG_DIR.parent / "eval" / "results"
LLM_PROVIDERS = ("anthropic", "gemini", "groq", "ollama", "mock", "none", "broken")
# Models used when LLM_MODEL_RCA / LLM_MODEL_FAST are unset, per provider (D-090).
DEFAULT_MODELS: dict[str, tuple[str, str]] = {
    "gemini": ("gemini-3.8-flash", "gemini-3.8-flash"),
    "groq": ("openai/gpt-oss-120b", "openai/gpt-oss-20b"),  # D-091
}
_DEFAULT_MODELS_OTHER = ("claude-sonnet-5-5", "claude-haiku-5-5")
GEMINI_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GROQ_DEFAULT_BASE_URL = "https://api.groq.com/openai/v1/"
AUTONOMY_MODES = ("off", "suggest", "auto")
# Placeholder values from .env.example: treated as "not set" (a real deployment must generate them).
_PLACEHOLDER_SECRETS = frozenset({"", "change-me"})


class SettingsError(ValueError):
    """A required variable is missing or malformed."""


def _bool(value: str) -> bool:
    lowered = value.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off", ""}:
        return False
    raise SettingsError(f"not a boolean: {value!r}")


def _secret(value: str | None) -> str | None:
    """A secret from the environment, or None when unset or still the .env.example placeholder."""
    v = (value or "").strip()
    return None if v in _PLACEHOLDER_SECRETS else v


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
    llm_provider: str = "none"  # anthropic | gemini | groq | ollama | mock | none | broken
    anthropic_api_key: str | None = None  # secret: never logged, never repr'd
    gemini_api_key: str | None = None  # secret: never logged, never repr'd (D-090)
    gemini_base_url: str = GEMINI_DEFAULT_BASE_URL
    groq_api_key: str | None = None  # secret: never logged, never repr'd (D-091)
    groq_base_url: str = GROQ_DEFAULT_BASE_URL
    llm_model_rca: str = "claude-sonnet-5-5"
    llm_model_fast: str = "claude-haiku-5-5"
    ollama_base_url: str = "http://host.docker.internal:11434"
    llm_daily_budget_usd: float = 5.0
    llm_config_path: Path = DEFAULT_LLM_CONFIG_PATH  # price table, timeouts, budgets
    llm_fixtures_dir: Path | None = None  # MockProvider fixtures (LLM_FIXTURES_DIR)
    # Phase 5: auth (D-010), executor, policy. Secrets: never logged, never repr'd.
    sentinel_env: str = "local"  # local | cloud
    jwt_secret: str | None = None
    admin_username: str = "admin"
    admin_password: str | None = None
    token_ttl_s: int = 28800
    executor_url: str = "http://sentinel-executor:8100"
    executor_shared_secret: str | None = None
    autonomy_mode: str = "auto"  # initial mode; the DB setting wins once someone changes it
    policy_path: Path = DEFAULT_POLICY_PATH
    approval_ttl_s: int = 600
    ticket_ttl_s: int = 300
    eval_results_path: Path = DEFAULT_EVAL_RESULTS_PATH  # Phase 10: directory with latest.json

    @property
    def auth_enabled(self) -> bool:
        """Login is enforced when a JWT secret and an admin password are configured (D-045).
        Without them (unit tests, bare dev runs) every request acts as the admin user."""
        return bool(self.jwt_secret and self.admin_password)

    @property
    def executor_enabled(self) -> bool:
        return bool(self.executor_shared_secret)

    def __repr__(self) -> str:  # keep the API key out of logs and tracebacks
        key = "set" if self.anthropic_api_key else "unset"
        gkey = "set" if self.gemini_api_key else "unset"
        qkey = "set" if self.groq_api_key else "unset"
        return (
            f"BrainSettings(db={'set' if self.db_url else 'unset'}, llm={self.llm_provider}, "
            f"rca_model={self.llm_model_rca}, anthropic_api_key={key}, gemini_api_key={gkey}, "
            f"groq_api_key={qkey}, "
            f"auth={'on' if self.auth_enabled else 'off'}, "
            f"executor={'on' if self.executor_enabled else 'off'}, autonomy={self.autonomy_mode})"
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
        default_rca, default_fast = DEFAULT_MODELS.get(provider, _DEFAULT_MODELS_OTHER)
        sentinel_env = (e.get("SENTINEL_ENV") or "local").strip().lower()
        autonomy = (e.get("AUTONOMY_MODE") or "auto").strip().lower()
        if autonomy not in AUTONOMY_MODES:
            raise SettingsError(f"AUTONOMY_MODE must be one of {AUTONOMY_MODES}, got {autonomy!r}")
        jwt_secret = _secret(e.get("JWT_SECRET"))
        admin_password = _secret(e.get("ADMIN_PASSWORD"))
        if sentinel_env == "cloud" and not (jwt_secret and admin_password):
            raise SettingsError("SENTINEL_ENV=cloud requires JWT_SECRET and ADMIN_PASSWORD")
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
            gemini_api_key=_secret(e.get("GEMINI_API_KEY")),
            gemini_base_url=(e.get("GEMINI_BASE_URL") or GEMINI_DEFAULT_BASE_URL).strip(),
            groq_api_key=_secret(e.get("GROQ_API_KEY")),
            groq_base_url=(e.get("GROQ_BASE_URL") or GROQ_DEFAULT_BASE_URL).strip(),
            llm_model_rca=e.get("LLM_MODEL_RCA") or default_rca,
            llm_model_fast=e.get("LLM_MODEL_FAST") or default_fast,
            ollama_base_url=(
                e.get("OLLAMA_BASE_URL") or "http://host.docker.internal:11434"
            ).rstrip("/"),
            llm_daily_budget_usd=budget,
            llm_config_path=Path(e.get("LLM_CONFIG", str(DEFAULT_LLM_CONFIG_PATH))),
            llm_fixtures_dir=Path(fixtures) if fixtures else None,
            sentinel_env=sentinel_env,
            jwt_secret=jwt_secret,
            admin_username=(e.get("ADMIN_USERNAME") or "admin").strip(),
            admin_password=admin_password,
            token_ttl_s=int(e.get("TOKEN_TTL_S", "28800")),
            executor_url=(e.get("EXECUTOR_URL") or "http://sentinel-executor:8100").rstrip("/"),
            executor_shared_secret=_secret(e.get("EXECUTOR_SHARED_SECRET")),
            autonomy_mode=autonomy,
            policy_path=Path(e.get("POLICY_CONFIG", str(DEFAULT_POLICY_PATH))),
            approval_ttl_s=int(e.get("APPROVAL_TTL_S", "600")),
            ticket_ttl_s=int(e.get("TICKET_TTL_S", "300")),
            eval_results_path=Path(e.get("EVAL_RESULTS_PATH") or DEFAULT_EVAL_RESULTS_PATH),
        )
