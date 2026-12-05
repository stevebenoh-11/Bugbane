"""Persistence layer: models, Alembic migration, catalog sync, session helpers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from sentinel_brain.catalog import Catalog, load_catalog
from sentinel_brain.db.catalog_sync import sync_catalog
from sentinel_brain.db.migrate import current_revision, upgrade_to_head
from sentinel_brain.db.models import Action, ActionPlan, Base, Incident, Service
from sentinel_brain.db.session import create_engine, make_sessionmaker, ping
from sentinel_brain.settings import DEFAULT_SERVICES_PATH

EXPECTED_TABLES = {
    "services",
    "deployments",
    "anomalies",
    "incidents",
    "incident_anomalies",
    "incident_events",
    "evidence",
    "hypotheses",
    "action_plans",
    "actions",
    "approvals",
    "verifications",
    "kb_entries",
    "audit_log",
    "eval_runs",
    "llm_calls",
    "agent_trace",
    "settings",
}


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    return f"sqlite+aiosqlite:///{tmp_path}/t.db"


@pytest.fixture
async def migrated(db_url: str) -> AsyncIterator[AsyncEngine]:
    await asyncio.to_thread(upgrade_to_head, db_url)
    engine = create_engine(db_url)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def sessionmaker(migrated: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_sessionmaker(migrated)


def _table_names(conn: Connection) -> set[str]:
    return set(inspect(conn).get_table_names())


async def test_upgrade_creates_all_tables_and_is_idempotent(db_url: str) -> None:
    assert await asyncio.to_thread(current_revision, db_url) is None
    await asyncio.to_thread(upgrade_to_head, db_url)
    await asyncio.to_thread(upgrade_to_head, db_url)  # second run is a no-op
    assert await asyncio.to_thread(current_revision, db_url) == "0004"

    engine = create_engine(db_url)
    try:
        async with engine.connect() as conn:
            names = await conn.run_sync(_table_names)
    finally:
        await engine.dispose()
    assert names - {"alembic_version"} == EXPECTED_TABLES
    assert set(Base.metadata.tables) == EXPECTED_TABLES


def test_upgrade_refuses_to_run_inside_event_loop(db_url: str) -> None:
    async def inner() -> None:
        upgrade_to_head(db_url)

    with pytest.raises(RuntimeError, match="to_thread"):
        asyncio.run(inner())


async def test_migration_matches_models(migrated: AsyncEngine) -> None:
    def diff(conn: Connection) -> list[Any]:
        ctx = MigrationContext.configure(conn, opts={"compare_type": True})
        return list(compare_metadata(ctx, Base.metadata))

    async with migrated.connect() as conn:
        differences = await conn.run_sync(diff)
    assert differences == []


async def test_sync_catalog_inserts_then_is_stable(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    catalog = load_catalog(DEFAULT_SERVICES_PATH)
    assert await sync_catalog(sessionmaker, catalog) == 6
    assert await sync_catalog(sessionmaker, catalog) == 0

    async with sessionmaker() as session:
        rows = {s.name: s for s in (await session.scalars(select(Service))).all()}
    assert set(rows) == set(catalog.names())
    gateway = rows["gateway"]
    assert gateway.kind == "service"
    assert gateway.criticality == "critical"
    assert gateway.user_facing is True
    assert gateway.owner == "team-edge"
    assert gateway.slo_latency_p95_ms == 500
    assert gateway.slo_error_rate == pytest.approx(0.02)
    assert gateway.declared_deps == ["orders", "inventory"]
    db = rows["shop-db"]
    assert db.kind == "database"
    assert db.slo_latency_p95_ms is None
    assert db.slo_error_rate is None
    assert db.declared_deps == []


async def test_sync_catalog_updates_changed_fields_and_never_deletes(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    catalog = load_catalog(DEFAULT_SERVICES_PATH)
    await sync_catalog(sessionmaker, catalog)

    raw = catalog.model_dump()
    for svc in raw["services"]:
        if svc["name"] == "orders":
            svc["criticality"] = "critical"
            svc["slo"] = {"latency_p95_ms": 350, "error_rate": 0.05}
            svc["depends_on"] = ["payments", "shop-db"]
    raw["services"] = [s for s in raw["services"] if s["name"] != "gateway"]
    changed = Catalog.model_validate(raw)

    assert await sync_catalog(sessionmaker, changed) == 1

    async with sessionmaker() as session:
        orders = await session.get(Service, "orders")
        gateway = await session.get(Service, "gateway")
    assert orders is not None
    assert orders.criticality == "critical"
    assert orders.slo_latency_p95_ms == 350
    assert orders.slo_error_rate == pytest.approx(0.05)
    assert orders.declared_deps == ["payments", "shop-db"]
    assert gateway is not None  # removed from the catalog but kept in the table


async def test_action_idempotency_key_is_unique(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with sessionmaker() as session:
        incident = Incident(title="orders memory", state="OPEN", severity="critical")
        session.add(incident)
        await session.flush()
        plan = ActionPlan(incident_id=incident.id, steps=[], risk_tier="T1", policy_decision="auto")
        session.add(plan)
        await session.flush()
        session.add(
            Action(
                incident_id=incident.id,
                plan_id=plan.id,
                action_id="restart_service",
                params={"service": "orders"},
                idempotency_key="INC-0001:PLAN-0001:0",
                state="pending",
            )
        )
        await session.commit()
        assert incident.id == 1

    async with sessionmaker() as session:
        session.add(
            Action(
                incident_id=1,
                plan_id=1,
                action_id="restart_service",
                params={"service": "orders"},
                idempotency_key="INC-0001:PLAN-0001:0",
                state="pending",
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_invalid_enum_value_is_rejected(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with sessionmaker() as session:
        session.add(Incident(title="x", state="NOT_A_STATE", severity="critical"))
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_foreign_keys_are_enforced_on_sqlite(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with sessionmaker() as session:
        session.add(ActionPlan(incident_id=999, steps=[], risk_tier="T1", policy_decision="auto"))
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_ping_true_for_good_engine(migrated: AsyncEngine) -> None:
    assert await ping(migrated) is True


async def test_ping_false_for_unreachable_database(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/missing/dir/t.db")
    try:
        assert await ping(engine) is False
    finally:
        await engine.dispose()
