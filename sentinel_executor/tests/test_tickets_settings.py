from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from sentinel_executor.settings import ExecutorSettings, SettingsError, parse_docker_host
from sentinel_executor.tests.helpers import NOW
from sentinel_executor.tickets import (
    Ticket,
    canonical_json,
    expiry_problem,
    sign,
    verify_signature,
)

# Shared test vector: the brain side asserts the same signature (docs/API.md "Executor").
VECTOR_TICKET = {
    "ticket_id": "TKT-00000001",
    "action_id": "restart_service",
    "params": {"service": "orders"},
    "incident_id": "INC-0004",
    "idempotency_key": "INC-0004:PLAN-0005:0",
    "origin": "planner",
    "issued_at": "2026-12-05T10:16:30Z",
    "expires_at": "2026-12-05T10:21:30Z",
}
VECTOR_SECRET = "test-secret"  # noqa: S105 (shared test vector)
VECTOR_SIGNATURE = "397c7c724127707d174659a729f9ef3b43727a55182e9d4d04ee187772f5e442"


@pytest.mark.unit
def test_signature_matches_the_shared_test_vector() -> None:
    assert sign(VECTOR_SECRET, VECTOR_TICKET) == VECTOR_SIGNATURE
    assert verify_signature(VECTOR_SECRET, VECTOR_TICKET, VECTOR_SIGNATURE)


@pytest.mark.unit
def test_canonical_json_sorts_keys_compactly_and_keeps_utf8() -> None:
    assert canonical_json({"b": 1, "a": {"d": "é", "c": [1, 2]}}) == (
        '{"a":{"c":[1,2],"d":"é"},"b":1}'.encode()
    )


@pytest.mark.unit
def test_any_change_to_the_ticket_breaks_the_signature() -> None:
    tampered = {**VECTOR_TICKET, "params": {"service": "payments"}}

    assert not verify_signature(VECTOR_SECRET, tampered, VECTOR_SIGNATURE)
    assert not verify_signature("other-secret", VECTOR_TICKET, VECTOR_SIGNATURE)
    assert not verify_signature(VECTOR_SECRET, VECTOR_TICKET, "zz" * 32)


@pytest.mark.unit
def test_expiry_rules() -> None:
    ticket = Ticket.model_validate(VECTOR_TICKET)

    assert expiry_problem(ticket, NOW) is None
    assert expiry_problem(ticket, ticket.expires_at) == "ticket has expired"
    assert expiry_problem(ticket, ticket.issued_at - timedelta(seconds=61)) is not None
    assert expiry_problem(ticket, ticket.issued_at - timedelta(seconds=59)) is None


@pytest.mark.unit
@pytest.mark.parametrize("secret", ["", "change-me"])
def test_settings_refuse_missing_or_placeholder_secret(secret: str) -> None:
    with pytest.raises(SettingsError):
        ExecutorSettings.from_env({"EXECUTOR_SHARED_SECRET": secret})
    with pytest.raises(SettingsError):
        ExecutorSettings.from_env({})


@pytest.mark.unit
def test_settings_from_env_defaults_and_secret_hidden_from_repr() -> None:
    s = ExecutorSettings.from_env(
        {"EXECUTOR_SHARED_SECRET": "s3cr3t-value", "SHOP_ADMIN_TOKEN": "adm1n-value"}
    )

    assert s.docker.uds == "/var/run/docker.sock"
    assert s.state_dir == Path("/data")
    assert s.redis_url == "redis://redis:6379/0"
    assert s.admin_urls["inventory"] == "http://inventory:8003"
    assert s.health_wait_s == 60.0
    assert "s3cr3t-value" not in repr(s)
    assert "adm1n-value" not in repr(s)


@pytest.mark.unit
def test_settings_parse_overrides() -> None:
    s = ExecutorSettings.from_env(
        {
            "EXECUTOR_SHARED_SECRET": "x",
            "DOCKER_HOST": "tcp://docker:2375",
            "SHOP_ADMIN_URLS": "gateway=http://gw:1/, orders=http://o:2",
            "HEALTH_WAIT_S": "5",
        }
    )

    assert s.docker.base_url == "http://docker:2375"
    assert s.docker.uds is None
    assert dict(s.admin_urls) == {"gateway": "http://gw:1", "orders": "http://o:2"}
    assert s.health_wait_s == 5.0
    with pytest.raises(SettingsError):
        parse_docker_host("ssh://host")
    with pytest.raises(SettingsError):
        ExecutorSettings.from_env({"EXECUTOR_SHARED_SECRET": "x", "HEALTH_WAIT_S": "-1"})
