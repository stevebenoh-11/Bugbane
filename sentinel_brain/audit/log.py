"""Hash-chained, append-only audit log (BUILD_PLAN 8.11, docs/API.md "Audit", D-011).

Every entry links to the previous one:

    hash = sha256(prev_hash + canonical_json({"seq", "ts", "actor", "event", "payload"}))

with `ts` rendered as ISO-8601 UTC at microsecond precision (`2026-12-05T10:15:30.123456Z`): both
SQLite (via `UTCDateTime`) and PostgreSQL `timestamptz` store microseconds, so the value read back
hashes to the same bytes. The genesis `prev_hash` is 64 zeros.

Single writer (D-011): appends are serialized by an in-process `asyncio.Lock` and, on PostgreSQL,
by a transaction-scoped advisory lock taken before the last row is read, so two brains (or a
restart overlapping the old process) can never fork the chain. `seq` is assigned explicitly as
last + 1 inside that transaction. Create one `HashChainAuditLog` per process and share it.

Payloads must be JSON objects (NaN/Infinity rejected); they are stored and hashed in their JSON
round-tripped form. NEVER put secrets (passwords, tokens, the executor secret, ticket signatures,
API keys) in a payload: the log is append-only and readable by every authenticated user.

`verify()` walks every row in seq order and reports the first row whose seq, prev_hash link or
recomputed hash does not match (a tampered payload, a deleted or reordered row). Removing rows from
the very end of the chain cannot be detected by the chain alone.
"""

from __future__ import annotations

import asyncio
import builtins
import hashlib
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel_brain.db.models import AuditLog
from sentinel_brain.policy.model import GENESIS_HASH, AuditEntry, AuditVerification
from sentinel_brain.policy.tickets import canonical_json

# pg_advisory_xact_lock key reserved for the audit chain ("SNTLAUDT" as a positive int64).
ADVISORY_LOCK_KEY: Final = 0x534E544C41554454
MAX_LIST_LIMIT: Final = 1000
_FIELD_MAX: Final = 64  # actor / event column width
_VERIFY_BATCH: Final = 500
_APPEND_RETRIES: Final = 3


class AuditPayloadError(ValueError):
    """The payload (or actor/event) cannot be recorded: not a JSON object, NaN, too long..."""


def format_ts(ts: datetime) -> str:
    """The hashed timestamp form: ISO-8601 UTC, microseconds, `Z` suffix."""
    if ts.tzinfo is None:
        raise ValueError("naive datetime; use timezone-aware UTC datetimes")
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def entry_hash(prev_hash: str, seq: int, ts: datetime, actor: str, event: str, payload: Any) -> str:
    body = canonical_json(
        {"seq": seq, "ts": format_ts(ts), "actor": actor, "event": event, "payload": payload}
    )
    return hashlib.sha256(prev_hash.encode("utf-8") + body).hexdigest()


def normalize_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """JSON round trip (what the DB will return), rejecting NaN/Infinity and non-JSON values."""
    if not isinstance(payload, Mapping):
        raise AuditPayloadError("audit payload must be a JSON object")
    try:
        text_ = json.dumps(dict(payload), allow_nan=False, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise AuditPayloadError(f"audit payload is not JSON-serializable: {exc}") from exc
    loaded: dict[str, Any] = json.loads(text_)
    return loaded


def _check_label(name: str, value: str) -> None:
    if not isinstance(value, str) or not value or len(value) > _FIELD_MAX:
        raise AuditPayloadError(f"audit {name} must be a non-empty string of <= {_FIELD_MAX} chars")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _to_entry(row: AuditLog) -> AuditEntry:
    return AuditEntry(
        seq=row.seq,
        ts=row.ts,
        actor=row.actor,
        event=row.event,
        payload=row.payload,
        prev_hash=row.prev_hash,
        hash=row.hash,
    )


def _row_ok(row: AuditLog, expected_seq: int, prev_hash: str) -> bool:
    if row.seq != expected_seq or row.prev_hash != prev_hash:
        return False
    try:
        recomputed = entry_hash(row.prev_hash, row.seq, row.ts, row.actor, row.event, row.payload)
    except (TypeError, ValueError):  # a tampered row that no longer serializes
        return False
    return recomputed == row.hash


class HashChainAuditLog:
    """`AuditSink` + `AuditReader` over the `audit_log` table."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._clock = clock or _utcnow
        self._lock = asyncio.Lock()

    async def append(
        self, actor: str, event: str, payload: Mapping[str, Any], ts: datetime | None = None
    ) -> AuditEntry:
        """Append one entry and return it (with its seq and hash). Never put secrets in payload."""
        _check_label("actor", actor)
        _check_label("event", event)
        body = normalize_payload(payload)
        when = ts if ts is not None else self._clock()
        if when.tzinfo is None:
            raise ValueError("naive datetime; use timezone-aware UTC datetimes")
        when = when.astimezone(UTC)
        async with self._lock:
            for attempt in range(1, _APPEND_RETRIES + 1):
                try:
                    return await self._append_once(actor, event, body, when)
                except IntegrityError:
                    # Another writer outside this process won the seq (only possible without
                    # the PostgreSQL advisory lock, e.g. two processes on SQLite): re-read, retry.
                    if attempt == _APPEND_RETRIES:
                        raise
        raise AssertionError("unreachable")  # pragma: no cover

    async def _append_once(
        self, actor: str, event: str, payload: dict[str, Any], ts: datetime
    ) -> AuditEntry:
        async with self._sessionmaker() as session, session.begin():
            if session.get_bind().dialect.name == "postgresql":
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(:key)"), {"key": ADVISORY_LOCK_KEY}
                )
            last = (
                await session.execute(
                    select(AuditLog.seq, AuditLog.hash).order_by(AuditLog.seq.desc()).limit(1)
                )
            ).first()
            seq = last.seq + 1 if last is not None else 1
            prev_hash = last.hash if last is not None else GENESIS_HASH
            digest = entry_hash(prev_hash, seq, ts, actor, event, payload)
            session.add(
                AuditLog(
                    seq=seq,
                    ts=ts,
                    actor=actor,
                    event=event,
                    payload=payload,
                    prev_hash=prev_hash,
                    hash=digest,
                )
            )
        return AuditEntry(
            seq=seq,
            ts=ts,
            actor=actor,
            event=event,
            payload=payload,
            prev_hash=prev_hash,
            hash=digest,
        )

    async def verify(self) -> AuditVerification:
        """Recompute the whole chain; `first_bad_seq` is the first row that does not check out."""
        checked_at = self._clock()
        expected_seq = 1
        prev_hash = GENESIS_HASH
        first_bad: int | None = None
        async with self._sessionmaker() as session:
            entries = (await session.execute(select(func.count(AuditLog.seq)))).scalar_one()
            last_seq = 0
            while first_bad is None:
                rows = (
                    await session.scalars(
                        select(AuditLog)
                        .where(AuditLog.seq > last_seq)
                        .order_by(AuditLog.seq)
                        .limit(_VERIFY_BATCH)
                    )
                ).all()
                if not rows:
                    break
                for row in rows:
                    if not _row_ok(row, expected_seq, prev_hash):
                        first_bad = row.seq
                        break
                    prev_hash = row.hash
                    expected_seq += 1
                last_seq = rows[-1].seq
        return AuditVerification(
            intact=first_bad is None,
            entries=entries,
            first_bad_seq=first_bad,
            checked_at=checked_at,
        )

    # `builtins.list`: inside the class body the bare name `list` is this method.
    async def list(
        self, limit: int = 100, after_seq: int = 0
    ) -> tuple[builtins.list[AuditEntry], int]:
        """Entries with seq > after_seq, oldest first (at most MAX_LIST_LIMIT); total = all."""
        if limit < 1:
            raise ValueError("limit must be >= 1")
        limit = min(limit, MAX_LIST_LIMIT)
        async with self._sessionmaker() as session:
            rows = (
                await session.scalars(
                    select(AuditLog)
                    .where(AuditLog.seq > after_seq)
                    .order_by(AuditLog.seq)
                    .limit(limit)
                )
            ).all()
            total = (await session.execute(select(func.count(AuditLog.seq)))).scalar_one()
        return [_to_entry(row) for row in rows], total
