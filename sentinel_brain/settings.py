"""Brain configuration from environment variables. Secrets are never logged or given defaults."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"  # /app/config in the container
DEFAULT_SERVICES_PATH = CONFIG_DIR / "services.yaml"
DEFAULT_DETECTION_PATH = CONFIG_DIR / "detection.yaml"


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

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> BrainSettings:
        e = os.environ if env is None else env
        interval = float(e.get("SAMPLE_INTERVAL_S", "5"))
        if interval <= 0:
            raise SettingsError("SAMPLE_INTERVAL_S must be > 0")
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
        )
