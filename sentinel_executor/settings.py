"""Executor settings, read once from the environment. Secrets never appear in repr or logs."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Final

PLACEHOLDER_SECRET: Final = "change-me"  # noqa: S105 (the .env.example placeholder, rejected)
DEFAULT_ADMIN_URLS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "gateway": "http://gateway:8080",
        "orders": "http://orders:8001",
        "payments": "http://payments:8002",
        "inventory": "http://inventory:8003",
    }
)


class SettingsError(ValueError):
    """The environment is missing or has an invalid setting; the executor refuses to start."""


@dataclass(frozen=True, slots=True)
class DockerEndpoint:
    """How to reach the Docker Engine API: a unix socket path or an HTTP base URL."""

    base_url: str
    uds: str | None = None


def parse_docker_host(docker_host: str) -> DockerEndpoint:
    if docker_host.startswith("unix://"):
        path = docker_host.removeprefix("unix://")
        if not path.startswith("/"):
            raise SettingsError(f"DOCKER_HOST unix socket path must be absolute: {docker_host!r}")
        return DockerEndpoint(base_url="http://docker", uds=path)
    if docker_host.startswith("tcp://"):
        return DockerEndpoint(base_url="http://" + docker_host.removeprefix("tcp://"))
    if docker_host.startswith(("http://", "https://")):
        return DockerEndpoint(base_url=docker_host.rstrip("/"))
    raise SettingsError(f"DOCKER_HOST must be unix://, tcp:// or http(s)://, got {docker_host!r}")


def _parse_admin_urls(raw: str | None) -> Mapping[str, str]:
    """`SHOP_ADMIN_URLS="gateway=http://gateway:8080,orders=http://orders:8001,..."`."""
    if not raw:
        return DEFAULT_ADMIN_URLS
    urls: dict[str, str] = {}
    for item in raw.split(","):
        name, sep, url = item.strip().partition("=")
        if not sep or not name.strip() or not url.strip().startswith(("http://", "https://")):
            raise SettingsError(f"SHOP_ADMIN_URLS entry must be <service>=<http url>: {item!r}")
        urls[name.strip()] = url.strip().rstrip("/")
    return MappingProxyType(urls)


def _positive_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise SettingsError(f"{name} must be a number, got {raw!r}") from exc
    if value <= 0:
        raise SettingsError(f"{name} must be > 0, got {raw!r}")
    return value


@dataclass(frozen=True, slots=True)
class ExecutorSettings:
    shared_secret: str = field(repr=False)
    docker: DockerEndpoint = DockerEndpoint(base_url="http://docker", uds="/var/run/docker.sock")
    state_dir: Path = Path("/data")
    shop_admin_token: str = field(default="", repr=False)
    redis_url: str = field(default="redis://redis:6379/0", repr=False)
    shoplite_image: str = "shoplite"
    admin_urls: Mapping[str, str] = DEFAULT_ADMIN_URLS
    health_wait_s: float = 60.0
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if not self.shared_secret or self.shared_secret == PLACEHOLDER_SECRET:
            raise SettingsError(
                "EXECUTOR_SHARED_SECRET is unset or still the placeholder; refusing to start"
            )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ExecutorSettings:
        e = os.environ if env is None else env
        return cls(
            shared_secret=e.get("EXECUTOR_SHARED_SECRET", ""),
            docker=parse_docker_host(e.get("DOCKER_HOST") or "unix:///var/run/docker.sock"),
            state_dir=Path(e.get("EXECUTOR_STATE_DIR") or "/data"),
            shop_admin_token=e.get("SHOP_ADMIN_TOKEN", ""),
            redis_url=e.get("REDIS_URL") or "redis://redis:6379/0",
            shoplite_image=e.get("SHOPLITE_IMAGE") or "shoplite",
            admin_urls=_parse_admin_urls(e.get("SHOP_ADMIN_URLS")),
            health_wait_s=_positive_float(e, "HEALTH_WAIT_S", 60.0),
            log_level=(e.get("LOG_LEVEL") or "INFO").upper(),
        )
