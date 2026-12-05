"""Shared builders for the Phase 5 remediation repo/API tests (not a test module itself)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel_brain.db.migrate import upgrade_to_head
from sentinel_brain.db.models import Incident
from sentinel_brain.db.remediation_repo import RemediationRepo
from sentinel_brain.db.session import create_engine, make_sessionmaker

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def sqlite_url(tmp_path: Path) -> str:
    return f"sqlite+aiosqlite:///{tmp_path}/remediation.db"


@asynccontextmanager
async def migrated_sessionmaker(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    url = sqlite_url(tmp_path)
    await asyncio.to_thread(upgrade_to_head, url)
    engine = create_engine(url)
    try:
        yield make_sessionmaker(engine)
    finally:
        await engine.dispose()


async def add_incident(sm: async_sessionmaker[AsyncSession], title: str = "orders down") -> int:
    async with sm() as session, session.begin():
        row = Incident(title=title, severity="critical", opened_at=T0)
        session.add(row)
        await session.flush()
        return row.id


async def action_with_approval(
    repo: RemediationRepo,
    incident_id: int,
    key: str,
    *,
    requested: float = 0,
    ttl_s: float = 600,
) -> tuple[int, int]:
    """A pending ledger row plus its pending approval; returns (action pk, approval pk)."""
    action = await repo.create_action(
        incident_id=incident_id,
        plan_id=None,
        action_id="rollback_deployment",
        params={"service": "payments", "target_version": "v1"},
        risk_tier="T2",
        origin="planner",
        idempotency_key=key,
        state="pending",
        ts=at(requested),
    )
    approval = await repo.create_approval(
        incident_id,
        action.id,
        {"what": {"action_id": "rollback_deployment"}, "risk_tier": "T2"},
        requested_at=at(requested),
        expires_at=at(requested + ttl_s),
    )
    return action.id, approval.id
