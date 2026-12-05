"""Runtime configuration, read once from the environment and then immutable."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal, cast

Role = Literal["gateway", "orders", "payments", "inventory"]
BugMode = Literal["none", "slow_query_and_500s"]

ROLES: Final[tuple[Role, ...]] = ("gateway", "orders", "payments", "inventory")
SERVICE_PORTS: Final[Mapping[str, int]] = {
    "gateway": 8080,
    "orders": 8001,
    "payments": 8002,
    "inventory": 8003,
}
# Call graph (D-022): gateway → orders → payments, orders → inventory, gateway → inventory.
DOWNSTREAMS: Final[Mapping[Role, tuple[str, ...]]] = {
    "gateway": ("orders", "inventory"),
    "orders": ("payments", "inventory"),
    "payments": (),
    "inventory": (),
}
DB_ROLES: Final[frozenset[Role]] = frozenset({"orders", "payments", "inventory"})
CACHE_ROLES: Final[frozenset[Role]] = frozenset({"orders"})
BUG_MODES: Final[tuple[BugMode, ...]] = ("none", "slow_query_and_500s")


class SettingsError(ValueError):
    """The environment is missing a setting or has an invalid one."""


@dataclass(frozen=True)
class Settings:
    service: Role
    version: str
    bug_mode: BugMode
    chaos_enabled: bool
    chaos_token: str
    admin_token: str
    db_dsn: str | None = None
    redis_url: str | None = None
    db_pool_size: int = 5
    downstream_timeout_s: float = 5.0

    @property
    def port(self) -> int:
        return SERVICE_PORTS[self.service]

    @property
    def downstreams(self) -> tuple[str, ...]:
        return DOWNSTREAMS[self.service]

    @property
    def uses_db(self) -> bool:
        return self.service in DB_ROLES

    @property
    def uses_cache(self) -> bool:
        return self.service in CACHE_ROLES

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        source = os.environ if env is None else env
        service = _choice(source, "SERVICE_NAME", ROLES, default="")
        bug_mode = _choice(source, "BUG_MODE", BUG_MODES, default="none")
        chaos_enabled = source.get("CHAOS_ENABLED", "false").strip().lower() == "true"
        chaos_token = source.get("CHAOS_TOKEN", "")
        admin_token = source.get("SHOP_ADMIN_TOKEN", "")
        db_dsn = source.get("DB_DSN") or None
        redis_url = source.get("REDIS_URL") or None

        if chaos_enabled and not chaos_token:
            raise SettingsError("CHAOS_TOKEN is required when CHAOS_ENABLED=true")
        if not admin_token:
            raise SettingsError("SHOP_ADMIN_TOKEN is required")
        if service in DB_ROLES and db_dsn is None:
            raise SettingsError(f"DB_DSN is required for {service}")
        if service in CACHE_ROLES and redis_url is None:
            raise SettingsError(f"REDIS_URL is required for {service}")

        return cls(
            service=cast(Role, service),
            version=source.get("SERVICE_VERSION", "dev"),
            bug_mode=cast(BugMode, bug_mode),
            chaos_enabled=chaos_enabled,
            chaos_token=chaos_token,
            admin_token=admin_token,
            db_dsn=db_dsn,
            redis_url=redis_url,
            db_pool_size=int(source.get("DB_POOL_SIZE", "5")),
            downstream_timeout_s=float(source.get("DOWNSTREAM_TIMEOUT_S", "5")),
        )


def _choice(source: Mapping[str, str], key: str, allowed: tuple[str, ...], default: str) -> str:
    value = source.get(key, default)
    if value not in allowed:
        raise SettingsError(f"{key} must be one of {allowed}, got {value!r}")
    return value
