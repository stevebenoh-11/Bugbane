"""Chaos Lab configuration, read from the environment (the brain container already receives
`CHAOS_ENABLED` and `CHAOS_TOKEN` from docker-compose.yml).

| Variable | Default | Meaning |
|---|---|---|
| `CHAOS_ENABLED` | `true` when `SENTINEL_ENV=local`, else `false` | master switch |
| `CHAOS_TOKEN` | unset | `X-Chaos-Token` sent to ShopLite (secret: never logged or repr'd) |
| `CHAOS_<SERVICE>_URL` | `http://<service>:<port>` | e.g. `CHAOS_ORDERS_URL=http://orders:8001` |
| `LOADGEN_URL` | `http://loadgen:8090` | load generator control API |
| `CHAOS_TIMEOUT_S` | `10` | per-request timeout |

Production mode (`SENTINEL_ENV=production|prod`) always disables the lab, whatever
`CHAOS_ENABLED` says. `SENTINEL_ENV=cloud` (the hosted demo) follows `CHAOS_ENABLED`.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final, Literal

SHOP_SERVICES: Final[tuple[str, ...]] = ("gateway", "orders", "payments", "inventory")
SHOP_PORTS: Final[Mapping[str, int]] = {
    "gateway": 8080,
    "orders": 8001,
    "payments": 8002,
    "inventory": 8003,
}
DEFAULT_LOADGEN_URL: Final = "http://loadgen:8090"
DEFAULT_TIMEOUT_S: Final = 10.0
PRODUCTION_ENVS: Final = frozenset({"production", "prod"})
_TRUE: Final = frozenset({"1", "true", "yes", "on"})
_FALSE: Final = frozenset({"0", "false", "no", "off"})
# The .env.example placeholder still works against ShopLite (it only needs a non-empty token that
# matches), so it is NOT treated as unset here, unlike the brain's own secrets.

DisabledReason = Literal["production", "flag"]


class ChaosConfigError(ValueError):
    """A chaos variable is malformed."""


def _flag(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ChaosConfigError(f"CHAOS_ENABLED is not a boolean: {raw!r}")


def default_service_urls() -> dict[str, str]:
    return {name: f"http://{name}:{port}" for name, port in SHOP_PORTS.items()}


@dataclass(frozen=True, slots=True)
class ChaosConfig:
    enabled: bool
    production: bool = False
    token: str | None = field(default=None, repr=False)  # secret
    service_urls: Mapping[str, str] = field(default_factory=default_service_urls)
    loadgen_url: str = DEFAULT_LOADGEN_URL
    timeout_s: float = DEFAULT_TIMEOUT_S

    @property
    def active(self) -> bool:
        """The lab may inject faults: enabled and not in production mode."""
        return self.enabled and not self.production

    @property
    def disabled_reason(self) -> DisabledReason | None:
        if self.production:
            return "production"
        if not self.enabled:
            return "flag"
        return None

    def __repr__(self) -> str:  # keep the token out of logs and tracebacks
        return (
            f"ChaosConfig(enabled={self.enabled}, production={self.production}, "
            f"token={'set' if self.token else 'unset'}, loadgen_url={self.loadgen_url!r})"
        )

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, sentinel_env: str | None = None
    ) -> ChaosConfig:
        e = os.environ if env is None else env
        mode = (sentinel_env or e.get("SENTINEL_ENV") or "local").strip().lower()
        production = mode in PRODUCTION_ENVS
        enabled = _flag(e.get("CHAOS_ENABLED"), default=mode == "local")
        urls = default_service_urls()
        for name in SHOP_SERVICES:
            override = (e.get(f"CHAOS_{name.upper()}_URL") or "").strip()
            if override:
                urls[name] = override.rstrip("/")
        timeout = float(e.get("CHAOS_TIMEOUT_S") or DEFAULT_TIMEOUT_S)
        if timeout <= 0:
            raise ChaosConfigError("CHAOS_TIMEOUT_S must be > 0")
        token = (e.get("CHAOS_TOKEN") or "").strip() or None
        return cls(
            enabled=enabled,
            production=production,
            token=token,
            service_urls=urls,
            loadgen_url=(e.get("LOADGEN_URL") or DEFAULT_LOADGEN_URL).strip().rstrip("/"),
            timeout_s=timeout,
        )
