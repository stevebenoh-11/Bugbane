"""Test helpers: fixed clock, ticket factory, signing, the fake compose stack."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sentinel_executor.tests.fakes import MIB, FakeDocker
from sentinel_executor.tickets import sign

SECRET = "test-secret"  # noqa: S105 (test fixture)
ADMIN_TOKEN = "admin-token"  # noqa: S105 (test fixture)
NOW = datetime(2026, 12, 5, 10, 17, 0, tzinfo=UTC)


@dataclass
class Clock:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now


@dataclass
class TicketFactory:
    seq: int = 0
    issued_at: datetime = NOW - timedelta(seconds=30)
    ttl: timedelta = timedelta(minutes=5)
    defaults: dict[str, Any] = field(default_factory=dict)

    def __call__(
        self, action_id: str, params: dict[str, Any] | None = None, **overrides: Any
    ) -> dict[str, Any]:
        self.seq += 1
        ticket: dict[str, Any] = {
            "ticket_id": f"TKT-{self.seq:08x}",
            "action_id": action_id,
            "params": params if params is not None else {},
            "incident_id": "INC-0004",
            "idempotency_key": f"INC-0004:PLAN-0005:{self.seq}",
            "origin": "planner",
            "issued_at": self.issued_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "expires_at": (self.issued_at + self.ttl).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        ticket.update(overrides)
        return ticket


def signed(ticket: dict[str, Any], secret: str = SECRET) -> dict[str, Any]:
    return {"ticket": ticket, "signature": sign(secret, ticket)}


def stack() -> FakeDocker:
    """The compose stack as Docker sees it: four managed ShopLite services, redis + shop-db not."""
    docker = FakeDocker()
    docker.add(
        "sentinel-gateway-1",
        "gateway",
        ports={"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8080"}]},
    )
    for svc in ("orders", "payments", "inventory"):
        docker.add(f"sentinel-{svc}-1", svc)
    docker.add("sentinel-redis-1", "redis", managed=False, image="redis:7", memory=64 * MIB)
    docker.add("sentinel-shop-db-1", "shop-db", managed=False, image="postgres:16")
    return docker
