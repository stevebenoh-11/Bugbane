"""Upsert the service catalog (config/services.yaml) into the `services` table.

Portable select-then-insert/update (no PostgreSQL-only ON CONFLICT). Rows are never deleted: a
service removed from the catalog keeps its row so historical incidents still resolve.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel_brain.catalog import Catalog, ServiceSpec
from sentinel_brain.db.models import Service


def service_fields(spec: ServiceSpec) -> dict[str, Any]:
    """Column values for one catalog entry (everything except the `name` key)."""
    return {
        "kind": spec.kind,
        "criticality": spec.criticality,
        "owner": spec.owner,
        "user_facing": spec.user_facing,
        "slo_latency_p95_ms": spec.slo.latency_p95_ms if spec.slo else None,
        "slo_error_rate": spec.slo.error_rate if spec.slo else None,
        "declared_deps": list(spec.depends_on),
    }


async def sync_catalog(sessionmaker: async_sessionmaker[AsyncSession], catalog: Catalog) -> int:
    """Insert new services and update changed ones in one transaction.

    Returns the number of rows inserted or updated (0 when the table already matches).
    """
    written = 0
    async with sessionmaker() as session, session.begin():
        existing = {s.name: s for s in (await session.scalars(select(Service))).all()}
        for spec in catalog.services:
            fields = service_fields(spec)
            row = existing.get(spec.name)
            if row is None:
                session.add(Service(name=spec.name, **fields))
                written += 1
                continue
            changed = False
            for key, value in fields.items():
                if getattr(row, key) != value:
                    setattr(row, key, value)
                    changed = True
            if changed:
                written += 1
    return written
