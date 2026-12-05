"""Signed tickets (docs/API.md "Executor"): canonical JSON, HMAC-SHA256 signature, expiry.

The signature covers the ticket exactly as received (the raw JSON object), so verification never
depends on how this side would re-serialize a parsed model.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timedelta
from typing import Any, Final, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

MAX_CLOCK_SKEW: Final = timedelta(seconds=60)


def canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def sign(secret: str, ticket: dict[str, Any]) -> str:
    return hmac.new(secret.encode("utf-8"), canonical_json(ticket), hashlib.sha256).hexdigest()


def verify_signature(secret: str, ticket: dict[str, Any], signature: str) -> bool:
    expected = sign(secret, ticket)
    return hmac.compare_digest(expected.encode("ascii"), signature.lower().encode("utf-8"))


class Ticket(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ticket_id: str = Field(pattern=r"^TKT-[A-Za-z0-9-]{1,64}$")
    action_id: str = Field(min_length=1, max_length=64)
    params: dict[str, Any]
    incident_id: str | None = Field(default=None, max_length=64)
    idempotency_key: str = Field(min_length=1, max_length=200)
    origin: Literal["planner", "operator"]
    issued_at: AwareDatetime
    expires_at: AwareDatetime


def expiry_problem(ticket: Ticket, now: datetime) -> str | None:
    """Why the ticket is not valid at `now`, or None when it is."""
    if ticket.expires_at <= now:
        return "ticket has expired"
    if ticket.issued_at > now + MAX_CLOCK_SKEW:
        return "ticket is issued in the future"
    if ticket.expires_at <= ticket.issued_at:
        return "ticket expires before it is issued"
    return None
