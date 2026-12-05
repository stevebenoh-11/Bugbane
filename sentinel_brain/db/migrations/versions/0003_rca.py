"""RCA (Phase 4): agent_trace table; incident RCA fields; evidence.service; llm_calls details

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-05 18:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy of models.TRACE_AGENTS at this revision (migrations never import the models).
_TRACE_AGENTS = (
    "monitor",
    "correlator",
    "investigator",
    "diagnoser",
    "grounding",
    "planner",
    "policy",
    "executor",
    "verifier",
    "scribe",
)


def upgrade() -> None:
    op.create_table(
        "agent_trace",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("incident_id", sa.Integer(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("agent", sa.String(length=16), nullable=False),
        sa.Column("step", sa.String(length=64), nullable=False),
        sa.Column("input_summary", sa.Text(), nullable=False),
        sa.Column("output_summary", sa.Text(), nullable=False),
        sa.Column("duration_ms", sa.Float(), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=True),
        sa.Column("tokens_in", sa.Integer(), nullable=False),
        sa.Column("tokens_out", sa.Integer(), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "agent IN (" + ", ".join(f"'{a}'" for a in _TRACE_AGENTS) + ")",
            name=op.f("ck_agent_trace_agent"),
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            name=op.f("fk_agent_trace_incident_id_incidents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_trace")),
        sa.UniqueConstraint("incident_id", "seq", name=op.f("uq_agent_trace_incident_id_seq")),
    )
    with op.batch_alter_table("incidents") as batch_op:
        batch_op.add_column(sa.Column("rca_summary", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("missing_information", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("degraded_reason", sa.String(length=64), nullable=True))
    with op.batch_alter_table("evidence") as batch_op:
        batch_op.add_column(sa.Column("service", sa.String(length=63), nullable=True))
    with op.batch_alter_table("llm_calls") as batch_op:
        batch_op.add_column(sa.Column("prompt_version", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("error", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("llm_calls") as batch_op:
        batch_op.drop_column("error")
        batch_op.drop_column("prompt_version")
    with op.batch_alter_table("evidence") as batch_op:
        batch_op.drop_column("service")
    with op.batch_alter_table("incidents") as batch_op:
        batch_op.drop_column("degraded_reason")
        batch_op.drop_column("missing_information")
        batch_op.drop_column("rca_summary")
    op.drop_table("agent_trace")
