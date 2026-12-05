"""Verification persistence (Phase 6): implements `verification.model.VerificationStore`.

A row is inserted with `outcome` NULL when the stability window starts (the API shows it as
`pending`) and completed with the evaluated criteria, samples and outcome when it ends. Every public
method runs in its own short transaction and returns `VerificationRow` (never ORM objects).
`verification_out` renders the docs/API.md verification object (incident detail `verifications`,
WebSocket `verification.update`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Final, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel_brain.api.ids import format_id
from sentinel_brain.api.state import iso_z
from sentinel_brain.db.models import Action, Verification
from sentinel_brain.verification.model import Outcome, VerificationResult, VerificationRow

VERIFICATION_PREFIX: Final = "VER"
ACTION_PREFIX: Final = "ACT"


class VerificationRepo:
    """`VerificationStore` over an async sessionmaker."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sm = sessionmaker

    async def start_verification(
        self,
        action_pk: int,
        window_s: int,
        criteria: Sequence[Mapping[str, Any]],
        pre_action: Mapping[str, Any],
        ts: datetime,
    ) -> VerificationRow:
        async with self._sm() as session, session.begin():
            row = Verification(
                action_id=action_pk,
                window_s=int(window_s),
                criteria=[dict(c) for c in criteria],
                samples={},
                pre_action=dict(pre_action),
                started_at=ts,
                finished_at=None,
                outcome=None,
            )
            session.add(row)
            await session.flush()
            return _row(row)

    async def finish_verification(
        self, verification_pk: int, result: VerificationResult
    ) -> VerificationRow:
        """Store the evaluated criteria, samples, outcome and finished_at. LookupError for an
        unknown pk. (`result.reason` has no column: callers put it on the incident timeline.)"""
        data = result.as_json()
        async with self._sm() as session, session.begin():
            row = await session.get(Verification, verification_pk)
            if row is None:
                raise LookupError(f"verification {verification_pk} not found")
            row.criteria = list(data["criteria"])
            row.samples = dict(data["samples"])
            row.outcome = result.outcome
            row.finished_at = result.finished_at
            await session.flush()
            return _row(row)

    async def get_verification(self, verification_pk: int) -> VerificationRow | None:
        async with self._sm() as session:
            row = await session.get(Verification, verification_pk)
            return _row(row) if row is not None else None

    async def list_verifications(self, incident_id: int) -> list[VerificationRow]:
        """Every verification of the incident's actions, oldest first."""
        query = (
            select(Verification)
            .join(Action, Verification.action_id == Action.id)
            .where(Action.incident_id == incident_id)
            .order_by(Verification.id)
        )
        async with self._sm() as session:
            rows = (await session.scalars(query)).all()
            return [_row(r) for r in rows]


def _row(r: Verification) -> VerificationRow:
    return VerificationRow(
        id=r.id,
        action_pk=r.action_id,
        window_s=r.window_s,
        criteria=list(r.criteria or []),
        samples=dict(r.samples or {}),
        pre_action=dict(r.pre_action or {}),
        started_at=r.started_at,
        finished_at=r.finished_at,
        outcome=cast(Outcome | None, r.outcome),
    )


def _criterion_out(c: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "label": c.get("label"),
        "target": c.get("target"),
        "observed": c.get("observed"),
        "passed": c.get("passed"),
    }


def verification_out(
    row: VerificationRow, progress: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """The docs/API.md verification object. `outcome` is `pending` while the row is unfinished;
    a pending row can be overlaid with the Verifier's latest `progress` dict (criteria, samples,
    elapsed_s) for the WebSocket `verification.update` event."""
    pending = row.outcome is None
    criteria: Sequence[Mapping[str, Any]] = row.criteria
    samples: Mapping[str, Any] = row.samples
    if pending and progress is not None:
        criteria = progress.get("criteria", criteria)
        samples = progress.get("samples", samples)
    out: dict[str, Any] = {
        "id": format_id(VERIFICATION_PREFIX, row.id),
        "action_id": format_id(ACTION_PREFIX, row.action_pk),
        "window_s": row.window_s,
        "started_at": iso_z(row.started_at),
        "finished_at": iso_z(row.finished_at) if row.finished_at is not None else None,
        "criteria": [_criterion_out(c) for c in criteria],
        "samples": {k: [list(p) for p in v] for k, v in samples.items()},
        "pre_action": dict(row.pre_action),
        "outcome": row.outcome if row.outcome is not None else "pending",
    }
    if pending and progress is not None and "elapsed_s" in progress:
        out["elapsed_s"] = progress["elapsed_s"]
    return out
