"""HMAC-signed executor tickets (docs/API.md "Executor")."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from sentinel_brain.policy.model import Ticket
from sentinel_brain.policy.tickets import canonical_json, issue, sign, verify

SECRET = "test-secret"  # noqa: S105 - shared test-vector key, not a real secret
# Shared test vector: the executor asserts the same signature independently.
VECTOR = Ticket(
    ticket_id="TKT-00000001",
    action_id="restart_service",
    params={"service": "orders"},
    incident_id="INC-0004",
    idempotency_key="INC-0004:PLAN-0005:0",
    origin="planner",
    issued_at="2026-12-05T10:16:30Z",
    expires_at="2026-12-05T10:21:30Z",
)
VECTOR_CANONICAL = (
    b'{"action_id":"restart_service","expires_at":"2026-12-05T10:21:30Z",'
    b'"idempotency_key":"INC-0004:PLAN-0005:0","incident_id":"INC-0004",'
    b'"issued_at":"2026-12-05T10:16:30Z","origin":"planner","params":{"service":"orders"},'
    b'"ticket_id":"TKT-00000001"}'
)
VECTOR_SIGNATURE = "397c7c724127707d174659a729f9ef3b43727a55182e9d4d04ee187772f5e442"


def test_canonical_json_rules() -> None:
    assert canonical_json({"b": 1, "a": [1, {"d": None, "c": "é"}]}) == (
        '{"a":[1,{"c":"é","d":null}],"b":1}'.encode()
    )
    assert canonical_json(VECTOR.as_json()) == VECTOR_CANONICAL


def test_signature_test_vector() -> None:
    assert sign(VECTOR, SECRET) == VECTOR_SIGNATURE
    assert verify(VECTOR, VECTOR_SIGNATURE, SECRET)


def test_tampered_ticket_or_signature_fails() -> None:
    assert not verify(replace(VECTOR, params={"service": "payments"}), VECTOR_SIGNATURE, SECRET)
    assert not verify(replace(VECTOR, expires_at="2027-01-01T00:00:00Z"), VECTOR_SIGNATURE, SECRET)
    assert not verify(replace(VECTOR, origin="operator"), VECTOR_SIGNATURE, SECRET)
    assert not verify(VECTOR, VECTOR_SIGNATURE, "other-secret")
    assert not verify(VECTOR, VECTOR_SIGNATURE[:-1] + "0", SECRET)
    assert not verify(VECTOR, VECTOR_SIGNATURE.upper(), SECRET)
    assert not verify(VECTOR, "", SECRET)
    assert not verify(VECTOR, "é" * 64, SECRET)
    assert not verify(VECTOR, VECTOR_SIGNATURE, "")


def test_sign_requires_secret() -> None:
    with pytest.raises(ValueError, match="secret"):
        sign(VECTOR, "")


def test_issue_formats_times_and_ids() -> None:
    now = datetime(2026, 12, 5, 10, 16, 30, 987654, tzinfo=UTC)
    t = issue(
        "restart_service",
        {"service": "orders"},
        "INC-0004",
        "INC-0004:PLAN-0005:0",
        "planner",
        now,
        300,
    )
    assert re.fullmatch(r"TKT-[0-9a-f]{8}", t.ticket_id)
    assert t.issued_at == "2026-12-05T10:16:30Z"
    assert t.expires_at == "2026-12-05T10:21:30Z"
    assert t.as_json()["params"] == {"service": "orders"}
    assert verify(t, sign(t, SECRET), SECRET)
    other = issue("restart_service", {"service": "orders"}, None, "k", "operator", now, 300)
    assert other.ticket_id != t.ticket_id
    assert other.incident_id is None


def test_issue_normalizes_to_utc_and_rejects_bad_input() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    t = issue(
        "notify_oncall",
        {"message": "x"},
        None,
        "k",
        "operator",
        datetime(2026, 12, 5, 15, 46, 30, tzinfo=ist),
        60,
    )
    assert (t.issued_at, t.expires_at) == ("2026-12-05T10:16:30Z", "2026-12-05T10:17:30Z")
    with pytest.raises(ValueError, match="naive"):
        issue("flush_cache", {}, None, "k", "planner", datetime(2026, 12, 5, 10, 0), 60)
    with pytest.raises(ValueError, match="ttl"):
        issue("flush_cache", {}, None, "k", "planner", datetime.now(UTC), 0)
    with pytest.raises(ValueError, match="idempotency_key"):
        issue("flush_cache", {}, None, "", "planner", datetime.now(UTC), 60)
