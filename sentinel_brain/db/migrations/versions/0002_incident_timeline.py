"""incident timeline (incident_events) and incidents.root_candidates (Phase 3)

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-05 14:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy of models.TIMELINE_KINDS at this revision (migrations never import the models).
_TIMELINE_KINDS = (
    "detected",
    "correlated",
    "investigating",
    "diagnosed",
    "planned",
    "approval_requested",
    "approved",
    "rejected",
    "approval_expired",
    "executed",
    "verifying",
    "verified",
    "verification_failed",
    "undone",
    "resolved",
    "escalated",
    "security_flag",
)


def upgrade() -> None:
    op.create_table(
        "incident_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("incident_id", sa.Integer(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("message", sa.String(length=500), nullable=False),
        sa.Column("ref", sa.String(length=32), nullable=True),
        sa.CheckConstraint(
            "kind IN (" + ", ".join(f"'{k}'" for k in _TIMELINE_KINDS) + ")",
            name=op.f("ck_incident_events_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            name=op.f("fk_incident_events_incident_id_incidents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_incident_events")),
    )
    op.create_index(
        "ix_incident_events_incident_id_ts", "incident_events", ["incident_id", "ts"], unique=False
    )
    with op.batch_alter_table("incidents") as batch_op:
        batch_op.add_column(sa.Column("root_candidates", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("incidents") as batch_op:
        batch_op.drop_column("root_candidates")
    op.drop_index("ix_incident_events_incident_id_ts", table_name="incident_events")
    op.drop_table("incident_events")
