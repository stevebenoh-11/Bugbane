"""Signed execution tickets (docs/API.md "Executor", BUILD_PLAN 8.6).

The brain issues a ticket for every approved/auto action and signs it with HMAC-SHA256 over the
ticket's canonical JSON; the executor verifies the signature, the expiry and the idempotency key.
`canonical_json` must stay byte-identical with the executor's implementation (sorted keys, `,`/`:`
separators, UTF-8, non-ASCII kept as-is).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sentinel_brain.policy.model import Origin, Ticket


def canonical_json(obj: Any) -> bytes:
    """Deterministic JSON bytes used for signatures and the audit hash chain."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def iso_z(ts: datetime) -> str:
    """ISO-8601 UTC with a `Z` suffix at second precision: `2026-12-05T10:16:30Z`."""
    if ts.tzinfo is None:
        raise ValueError("naive datetime; use timezone-aware UTC datetimes")
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sign(ticket: Ticket, secret: str) -> str:
    """Hex HMAC-SHA256 of `canonical_json(ticket.as_json())` keyed with `secret`."""
    if not secret:
        raise ValueError("ticket signing secret is empty")
    return hmac.new(
        secret.encode("utf-8"), canonical_json(ticket.as_json()), hashlib.sha256
    ).hexdigest()


def verify(ticket: Ticket, signature: str, secret: str) -> bool:
    """Constant-time check of `signature` against the ticket; False on any mismatch."""
    if not secret or not isinstance(signature, str):
        return False
    expected = sign(ticket, secret)
    return hmac.compare_digest(expected.encode("ascii"), signature.encode("utf-8"))


def issue(
    action_id: str,
    params: Mapping[str, Any],
    incident_id: str | None,
    idempotency_key: str,
    origin: Origin,
    now: datetime,
    ttl_s: int,
) -> Ticket:
    """A fresh ticket valid for `ttl_s` seconds from `now` (truncated to whole seconds).

    `params` must already be validated by the catalog; `incident_id` is the API form (`INC-0004`).
    """
    if ttl_s <= 0:
        raise ValueError("ticket ttl must be positive")
    if not idempotency_key:
        raise ValueError("idempotency_key is required")
    if now.tzinfo is None:
        raise ValueError("naive datetime; use timezone-aware UTC datetimes")
    issued = now.astimezone(UTC).replace(microsecond=0)
    return Ticket(
        ticket_id=f"TKT-{secrets.token_hex(4)}",
        action_id=action_id,
        params=dict(params),
        incident_id=incident_id,
        idempotency_key=idempotency_key,
        origin=origin,
        issued_at=iso_z(issued),
        expires_at=iso_z(issued + timedelta(seconds=ttl_s)),
    )
