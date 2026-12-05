"""Knowledge base persistence (`KnowledgeBase`, BUILD_PLAN 8.8) plus its API shapes.

The `kb_entries` table stays small (one row per distinct failure mode and resolution action), so
matching scans every row and scores it in Python with `similarity`.

Operator feedback (thumbs up/down on the RCA) has no column of its own: it is stored inside the
`fingerprint` JSON under the reserved key `"feedback"` as `{"ratings": {"<incident id>": "up"}}`.
Keying by incident makes `record_feedback` idempotent (a second rating replaces the first) and the
up/down totals are counted from that map. `Fingerprint` parsing ignores the key, so the fingerprint
itself is unaffected; a dedicated `feedback` JSON column would be the cleaner long-term home.
"""

from __future__ import annotations

import builtins
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Final, Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel_brain.api.ids import format_id
from sentinel_brain.db.models import KBEntry
from sentinel_brain.kb.fingerprint import fingerprint_from_json, similarity
from sentinel_brain.kb.model import MATCH_THRESHOLD, Fingerprint, KBEntryOut, KBMatch

KB_PREFIX: Final = "KB"
INCIDENT_PREFIX: Final = "INC"
FEEDBACK_KEY: Final = "feedback"
RATINGS_KEY: Final = "ratings"
_CATEGORY_LEN: Final = 32
_SERVICE_LEN: Final = 63
_ACTION_LEN: Final = 64

Rating = Literal["up", "down"]


def _ratings(row: KBEntry) -> dict[str, str]:
    fb = (row.fingerprint or {}).get(FEEDBACK_KEY)
    raw = fb.get(RATINGS_KEY) if isinstance(fb, Mapping) else None
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): v for k, v in raw.items() if v in ("up", "down")}


def _entry_out(row: KBEntry) -> KBEntryOut:
    ratings = _ratings(row)
    return KBEntryOut(
        id=row.id,
        fingerprint=fingerprint_from_json(row.fingerprint or {}),
        resolution_action_id=row.resolution_action_id,
        success_count=row.success_count,
        failure_count=row.failure_count,
        last_incident_id=row.last_incident_id,
        feedback_up=sum(1 for v in ratings.values() if v == "up"),
        feedback_down=sum(1 for v in ratings.values() if v == "down"),
        updated_at=row.updated_at,
    )


def _rank_key(m: KBMatch) -> tuple[float, float, datetime, int]:
    """Best first when sorted descending: similarity, success rate, recency, id."""
    rate = m.entry.success_rate
    return (m.similarity, rate if rate is not None else -1.0, m.entry.updated_at, m.entry.id)


class KBRepo:
    """`KnowledgeBase` over an async sessionmaker (PostgreSQL or SQLite)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker

    async def best_match(
        self, fp: Fingerprint, *, exclude_incident_id: int | None = None
    ) -> KBMatch | None:
        """Most similar entry with similarity >= MATCH_THRESHOLD (ties: higher success rate, then
        most recently updated), or None. `exclude_incident_id` skips entries whose last incident is
        that one, so an incident whose own outcome is already recorded does not match itself."""
        async with self._sm() as session:
            rows = list(await session.scalars(select(KBEntry)))
        matches = [
            KBMatch(entry=e, similarity=s)
            for e in map(_entry_out, rows)
            if exclude_incident_id is None or e.last_incident_id != exclude_incident_id
            if (s := similarity(fp, e.fingerprint)) >= MATCH_THRESHOLD
        ]
        return max(matches, key=_rank_key) if matches else None

    async def record_outcome(
        self,
        fp: Fingerprint,
        incident_id: int,
        action_id: str,
        success: bool,
        ts: datetime,
    ) -> KBEntryOut:
        """Count the outcome on the most similar entry (>= threshold) for the same action, or
        create one. The stored fingerprint (and its feedback) is kept; counts, last incident and
        `updated_at` change."""
        async with self._sm() as session, session.begin():
            rows = list(
                await session.scalars(
                    select(KBEntry).where(KBEntry.resolution_action_id == action_id[:_ACTION_LEN])
                )
            )
            best: tuple[float, datetime, int, KBEntry] | None = None
            for row in rows:
                s = similarity(fp, fingerprint_from_json(row.fingerprint or {}))
                key = (s, row.updated_at, row.id, row)
                if s >= MATCH_THRESHOLD and (best is None or key[:3] > best[:3]):
                    best = key
            if best is None:
                row = KBEntry(
                    fingerprint=fp.as_json(),
                    category=fp.category[:_CATEGORY_LEN],
                    root_service=fp.root_service[:_SERVICE_LEN],
                    resolution_action_id=action_id[:_ACTION_LEN],
                    success_count=0,
                    failure_count=0,
                )
                session.add(row)
            else:
                row = best[3]
            if success:
                row.success_count = (row.success_count or 0) + 1
            else:
                row.failure_count = (row.failure_count or 0) + 1
            row.last_incident_id = incident_id
            row.updated_at = ts
            await session.flush()
            return _entry_out(row)

    async def record_feedback(self, incident_id: int, rating: Rating, ts: datetime) -> None:
        """Store `rating` for `incident_id` on the entry whose last incident it is (and on any
        entry that already holds a rating from it). Replaces an earlier rating from the same
        incident. No-op when no entry relates to the incident (e.g. nothing was executed yet)."""
        if rating not in ("up", "down"):
            raise ValueError(f"rating must be 'up' or 'down', not {rating!r}")
        key = str(incident_id)
        async with self._sm() as session, session.begin():
            rows = list(await session.scalars(select(KBEntry)))
            for row in rows:
                ratings = _ratings(row)
                if row.last_incident_id != incident_id and key not in ratings:
                    continue
                if ratings.get(key) == rating:
                    continue
                ratings[key] = rating
                data = dict(row.fingerprint or {})
                data[FEEDBACK_KEY] = {RATINGS_KEY: dict(sorted(ratings.items()))}
                row.fingerprint = data  # new object: JSON columns only track reassignment
                row.updated_at = ts

    async def list(self, limit: int = 50, offset: int = 0) -> tuple[builtins.list[KBEntryOut], int]:
        """Newest (most recently updated) first."""
        async with self._sm() as session:
            total = await session.scalar(select(func.count(KBEntry.id))) or 0
            rows = list(
                await session.scalars(
                    select(KBEntry)
                    .order_by(KBEntry.updated_at.desc(), KBEntry.id.desc())
                    .limit(limit)
                    .offset(offset)
                )
            )
        return [_entry_out(r) for r in rows], total


# --- API shapes (docs/API.md) ---------------------------------------------------------------------


def _incident_ref(n: int | None) -> str | None:
    return format_id(INCIDENT_PREFIX, n) if n is not None else None


def kb_entry_out(e: KBEntryOut) -> dict[str, Any]:
    """One `GET /api/kb` item."""
    rate = e.success_rate
    return {
        "id": format_id(KB_PREFIX, e.id),
        "fingerprint": e.fingerprint.as_json(),
        "category": e.fingerprint.category,
        "root_service": e.fingerprint.root_service,
        "resolution_action_id": e.resolution_action_id,
        "success_count": e.success_count,
        "failure_count": e.failure_count,
        "success_rate": round(rate, 3) if rate is not None else None,
        "last_incident_id": _incident_ref(e.last_incident_id),
        "feedback": {"up": e.feedback_up, "down": e.feedback_down},
    }


def kb_match_label(m: KBMatch) -> str:
    """`Seen before: INC-0001, resolved by restart_service (success 3/3)`."""
    e = m.entry
    total = e.success_count + e.failure_count
    seen = f"Seen before: {_incident_ref(e.last_incident_id) or 'an earlier incident'}"
    verb = "resolved by" if e.success_count > 0 else "tried"
    return f"{seen}, {verb} {e.resolution_action_id} (success {e.success_count}/{total})"


def kb_match_out(m: KBMatch) -> dict[str, Any]:
    """Incident detail `kb_match` (docs/API.md: `action_id` is the catalog action; the same value
    is repeated as `resolution_action_id` to match the `GET /api/kb` naming; `label` is the
    ready-made "Seen before" line)."""
    e = m.entry
    return {
        "entry_id": format_id(KB_PREFIX, e.id),
        "similarity": round(m.similarity, 2),
        "incident_id": _incident_ref(e.last_incident_id),
        "action_id": e.resolution_action_id,
        "resolution_action_id": e.resolution_action_id,
        "success_count": e.success_count,
        "failure_count": e.failure_count,
        "label": kb_match_label(m),
    }


__all__ = [
    "KBRepo",
    "kb_entry_out",
    "kb_match_label",
    "kb_match_out",
]
