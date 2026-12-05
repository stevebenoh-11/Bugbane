"""SQLAlchemy 2 typed declarative models (BUILD_PLAN section 7).

Portable on purpose: the same Alembic migration runs on PostgreSQL 16 (prod) and SQLite (tests).
JSON (not JSONB), enums as `String` + named `CHECK` constraints, timezone-aware timestamps that
always come back as UTC (SQLite drops the offset, `UTCDateTime` restores it). Integer
autoincrement primary keys; the API formats them as `INC-0001`, `AN-0001`, ... later.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Dialect,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Allowed values for String "enum" columns (single source of truth for CHECK constraints).
CRITICALITIES = ("critical", "high", "medium", "low")
NODE_KINDS = ("service", "database", "cache")
DEPLOYMENT_STATUSES = ("active", "rolled_back")
SEVERITIES = ("info", "warning", "critical")
ANOMALY_KINDS = ("observed", "predicted")
INCIDENT_STATES = (
    "OPEN",
    "INVESTIGATING",
    "DIAGNOSED",
    "AWAITING_APPROVAL",
    "REMEDIATING",
    "VERIFYING",
    "RESOLVED",
    "ESCALATED",
    "FAILED",
)
RCA_STATUSES = ("CONCLUSIVE", "INCONCLUSIVE")
EVIDENCE_KINDS = ("metric", "log", "event", "deploy", "graph", "kb", "runbook")
HYPOTHESIS_STATUSES = ("accepted", "rejected", "ungrounded")
RISK_TIERS = ("T0", "T1", "T2", "T3")
POLICY_DECISIONS = ("auto", "approval", "deny")
ACTION_STATES = ("pending", "approved", "executing", "succeeded", "failed", "undone", "denied")
ACTION_ORIGINS = ("planner", "operator")
APPROVAL_STATUSES = ("pending", "approved", "rejected", "expired")
APPROVAL_DECISIONS = ("approve", "reject")
VERIFICATION_OUTCOMES = ("success", "failed", "worse")
EVAL_MODES = ("ai", "rules_only")
# docs/API.md, GET /api/incidents/{id} -> timeline `kind`.
TIMELINE_KINDS = (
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
TIMELINE_MESSAGE_LEN = 500
# docs/API.md, GET /api/incidents/{id}/trace -> `agent` (investigation.model.TraceAgent).
TRACE_AGENTS = (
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
TRACE_STEP_LEN = 64

SERVICE_NAME_LEN = 63


def utcnow() -> datetime:
    return datetime.now(UTC)


def one_of(
    column: str, values: Sequence[str], name: str, *, nullable: bool = False
) -> CheckConstraint:
    """`CHECK (column IN (...))`; named so the naming convention yields `ck_<table>_<name>`."""
    allowed = ", ".join(f"'{v}'" for v in values)
    sql = f"{column} IN ({allowed})"
    if nullable:
        sql = f"{column} IS NULL OR {sql}"
    return CheckConstraint(sql, name=name)


class UTCDateTime(TypeDecorator[datetime]):
    """`TIMESTAMP WITH TIME ZONE` that stores UTC and always returns aware UTC datetimes."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime; use timezone-aware UTC datetimes")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {datetime: UTCDateTime()}  # noqa: RUF012 - SQLAlchemy class config


def _pk() -> Mapped[int]:
    return mapped_column(Integer, primary_key=True, autoincrement=True)


def _incident_fk(*, nullable: bool = False, ondelete: str = "CASCADE") -> Mapped[Any]:
    return mapped_column(
        ForeignKey("incidents.id", ondelete=ondelete), nullable=nullable, index=True
    )


class Service(Base):
    """One row per catalog entry (synced from config/services.yaml, never deleted)."""

    __tablename__ = "services"
    __table_args__ = (
        one_of("kind", NODE_KINDS, "kind"),
        one_of("criticality", CRITICALITIES, "criticality"),
    )

    name: Mapped[str] = mapped_column(String(SERVICE_NAME_LEN), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), default="service")
    criticality: Mapped[str] = mapped_column(String(16))
    owner: Mapped[str] = mapped_column(String(128), default="unowned")
    user_facing: Mapped[bool] = mapped_column(Boolean, default=False)
    slo_latency_p95_ms: Mapped[float | None] = mapped_column(Float)
    slo_error_rate: Mapped[float | None] = mapped_column(Float)
    declared_deps: Mapped[list[str]] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Deployment(Base):
    __tablename__ = "deployments"
    __table_args__ = (
        one_of("status", DEPLOYMENT_STATUSES, "status"),
        Index("ix_deployments_service_deployed_at", "service", "deployed_at"),
    )

    id: Mapped[int] = _pk()
    service: Mapped[str] = mapped_column(String(SERVICE_NAME_LEN))
    version: Mapped[str] = mapped_column(String(64))
    image: Mapped[str] = mapped_column(String(255))
    deployed_at: Mapped[datetime] = mapped_column(default=utcnow)
    status: Mapped[str] = mapped_column(String(16), default="active")
    known_good: Mapped[bool] = mapped_column(Boolean, default=False)


class Anomaly(Base):
    __tablename__ = "anomalies"
    __table_args__ = (
        one_of("severity", SEVERITIES, "severity"),
        one_of("kind", ANOMALY_KINDS, "kind"),
        Index("ix_anomalies_service_started_at", "service", "started_at"),
    )

    id: Mapped[int] = _pk()
    service: Mapped[str] = mapped_column(String(SERVICE_NAME_LEN))
    signal: Mapped[str] = mapped_column(String(64))
    detector: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(16), default="observed")
    value: Mapped[float] = mapped_column(Float)
    baseline: Mapped[float | None] = mapped_column(Float)
    threshold: Mapped[float | None] = mapped_column(Float)
    score: Mapped[float] = mapped_column(Float)
    severity: Mapped[str] = mapped_column(String(16))
    eta_s: Mapped[float | None] = mapped_column(Float)
    # signal/value/baseline mean +- std/threshold/human text (Phase 3 detectors fill it).
    explanation: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column()


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        one_of("state", INCIDENT_STATES, "state"),
        one_of("severity", SEVERITIES, "severity"),
        one_of("rca_status", RCA_STATUSES, "rca_status", nullable=True),
        Index("ix_incidents_state", "state"),
        Index("ix_incidents_opened_at", "opened_at"),
    )

    id: Mapped[int] = _pk()
    title: Mapped[str] = mapped_column(String(255))
    state: Mapped[str] = mapped_column(String(32), default="OPEN")
    severity: Mapped[str] = mapped_column(String(16))
    priority_score: Mapped[float] = mapped_column(Float, default=0.0)
    priority_breakdown: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    root_service: Mapped[str | None] = mapped_column(String(SERVICE_NAME_LEN))
    affected_services: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Correlator ranking: [{"service", "rank", "score", "reasons": [...]}, ...] (migration 0002).
    root_candidates: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    category: Mapped[str | None] = mapped_column(String(32))
    confidence: Mapped[float | None] = mapped_column(Float)
    rca_status: Mapped[str | None] = mapped_column(String(16))
    opened_at: Mapped[datetime] = mapped_column(default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column()
    mttd_s: Mapped[float | None] = mapped_column(Float)
    mttr_s: Mapped[float | None] = mapped_column(Float)
    degraded_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    security_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0)
    llm_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    feedback: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Phase 4 RCA (migration 0003).
    rca_summary: Mapped[str | None] = mapped_column(Text)
    missing_information: Mapped[list[str] | None] = mapped_column(JSON)
    degraded_reason: Mapped[str | None] = mapped_column(String(64))


class IncidentAnomaly(Base):
    __tablename__ = "incident_anomalies"

    incident_id: Mapped[int] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), primary_key=True
    )
    anomaly_id: Mapped[int] = mapped_column(
        ForeignKey("anomalies.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class IncidentEvent(Base):
    """One incident timeline entry (docs/API.md `timeline`), appended on every state change."""

    __tablename__ = "incident_events"
    __table_args__ = (
        one_of("kind", TIMELINE_KINDS, "kind"),
        Index("ix_incident_events_incident_id_ts", "incident_id", "ts"),
    )

    id: Mapped[int] = _pk()
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(default=utcnow)
    kind: Mapped[str] = mapped_column(String(32))
    message: Mapped[str] = mapped_column(String(TIMELINE_MESSAGE_LEN))
    ref: Mapped[str | None] = mapped_column(String(32))


class Evidence(Base):
    __tablename__ = "evidence"
    __table_args__ = (one_of("kind", EVIDENCE_KINDS, "kind"),)

    id: Mapped[int] = _pk()
    incident_id: Mapped[int] = _incident_fk()
    kind: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(512))
    summary: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    captured_at: Mapped[datetime] = mapped_column(default=utcnow)
    quarantined: Mapped[bool] = mapped_column(Boolean, default=False)
    service: Mapped[str | None] = mapped_column(String(SERVICE_NAME_LEN))  # migration 0003


class Hypothesis(Base):
    __tablename__ = "hypotheses"
    __table_args__ = (one_of("status", HYPOTHESIS_STATUSES, "status", nullable=True),)

    id: Mapped[int] = _pk()
    incident_id: Mapped[int] = _incident_fk()
    # Claims JSON: [{"text", "evidence_id" ("EV-0031"), "entity", "value", "verified", "reason"}].
    rank: Mapped[int] = mapped_column(Integer)
    root_service: Mapped[str] = mapped_column(String(SERVICE_NAME_LEN))
    category: Mapped[str] = mapped_column(String(32))
    explanation: Mapped[str] = mapped_column(Text)
    evidence_ids: Mapped[list[int]] = mapped_column(JSON, default=list)
    claims: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    llm_confidence: Mapped[float | None] = mapped_column(Float)
    grounding_score: Mapped[float | None] = mapped_column(Float)
    heuristic_agreement: Mapped[float | None] = mapped_column(Float)
    kb_match: Mapped[float | None] = mapped_column(Float)
    final_confidence: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str | None] = mapped_column(String(16))


class ActionPlan(Base):
    __tablename__ = "action_plans"
    __table_args__ = (
        one_of("risk_tier", RISK_TIERS, "risk_tier"),
        one_of("policy_decision", POLICY_DECISIONS, "policy_decision", nullable=True),
    )

    id: Mapped[int] = _pk()
    incident_id: Mapped[int] = _incident_fk()
    hypothesis_id: Mapped[int | None] = mapped_column(
        ForeignKey("hypotheses.id", ondelete="SET NULL"), index=True
    )
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    risk_tier: Mapped[str] = mapped_column(String(4))
    policy_decision: Mapped[str | None] = mapped_column(String(16))
    policy_reasons: Mapped[list[str]] = mapped_column(JSON, default=list)
    success_criteria: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    simulation: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Action(Base):
    """Action ledger. `idempotency_key` (e.g. `INC-0005:PLAN-0007:0`) is unique."""

    __tablename__ = "actions"
    __table_args__ = (
        one_of("state", ACTION_STATES, "state"),
        one_of("origin", ACTION_ORIGINS, "origin"),
        one_of("risk_tier", RISK_TIERS, "risk_tier", nullable=True),
        Index("ix_actions_state", "state"),
    )

    id: Mapped[int] = _pk()
    # Nullable: operator-originated actions (manual deploy) may have no incident or plan.
    incident_id: Mapped[int | None] = _incident_fk(nullable=True)
    plan_id: Mapped[int | None] = mapped_column(
        ForeignKey("action_plans.id", ondelete="CASCADE"), index=True
    )
    action_id: Mapped[str] = mapped_column(String(64))
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    risk_tier: Mapped[str | None] = mapped_column(String(4))
    origin: Mapped[str] = mapped_column(String(16), default="planner")
    undo_of: Mapped[int | None] = mapped_column(ForeignKey("actions.id", ondelete="SET NULL"))
    ticket_id: Mapped[str | None] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    state: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column()
    finished_at: Mapped[datetime | None] = mapped_column()
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = (
        one_of("status", APPROVAL_STATUSES, "status"),
        one_of("decision", APPROVAL_DECISIONS, "decision", nullable=True),
        Index("ix_approvals_status", "status"),
    )

    id: Mapped[int] = _pk()
    incident_id: Mapped[int] = _incident_fk()
    action_id: Mapped[int] = mapped_column(ForeignKey("actions.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    card: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    requested_at: Mapped[datetime] = mapped_column(default=utcnow)
    expires_at: Mapped[datetime] = mapped_column()
    decided_by: Mapped[str | None] = mapped_column(String(64))
    decision: Mapped[str | None] = mapped_column(String(16))
    reason: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column()


class Verification(Base):
    __tablename__ = "verifications"
    __table_args__ = (one_of("outcome", VERIFICATION_OUTCOMES, "outcome", nullable=True),)

    id: Mapped[int] = _pk()
    action_id: Mapped[int] = mapped_column(ForeignKey("actions.id", ondelete="CASCADE"), index=True)
    window_s: Mapped[int] = mapped_column(Integer)
    criteria: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    samples: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    pre_action: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    started_at: Mapped[datetime] = mapped_column(default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column()
    # NULL while the verification window is still running (API shows it as "pending").
    outcome: Mapped[str | None] = mapped_column(String(16))


class KBEntry(Base):
    __tablename__ = "kb_entries"
    __table_args__ = (Index("ix_kb_entries_category_root_service", "category", "root_service"),)

    id: Mapped[int] = _pk()
    fingerprint: Mapped[dict[str, Any]] = mapped_column(JSON)
    category: Mapped[str] = mapped_column(String(32))
    root_service: Mapped[str] = mapped_column(String(SERVICE_NAME_LEN))
    # Catalog action name (e.g. `restart_service`), not a ledger row id.
    resolution_action_id: Mapped[str] = mapped_column(String(64))
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    last_incident_id: Mapped[int | None] = mapped_column(
        ForeignKey("incidents.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class AuditLog(Base):
    """Append-only, hash-chained: `hash = sha256(prev_hash + canonical(row))`."""

    __tablename__ = "audit_log"

    seq: Mapped[int] = _pk()
    ts: Mapped[datetime] = mapped_column(default=utcnow)
    actor: Mapped[str] = mapped_column(String(64))
    event: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)


class Setting(Base):
    """Runtime settings changed through the API (migration 0004), e.g. key `autonomy_mode`."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON, nullable=False)
    updated_by: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class EvalRun(Base):
    __tablename__ = "eval_runs"
    __table_args__ = (
        one_of("mode", EVAL_MODES, "mode"),
        Index("ix_eval_runs_scenario_mode", "scenario", "mode"),
    )

    id: Mapped[int] = _pk()
    scenario: Mapped[str] = mapped_column(String(64))
    run_no: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(String(16))
    expected: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    actual: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class LLMCall(Base):
    __tablename__ = "llm_calls"

    id: Mapped[int] = _pk()
    # SET NULL: cost accounting survives incident deletion.
    incident_id: Mapped[int | None] = _incident_fk(nullable=True, ondelete="SET NULL")
    agent: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    prompt_version: Mapped[str | None] = mapped_column(String(64))  # migration 0003
    error: Mapped[str | None] = mapped_column(Text)


class AgentTrace(Base):
    """One agent step of an incident (docs/API.md `GET /api/incidents/{id}/trace`); `seq` counts
    1, 2, ... per incident."""

    __tablename__ = "agent_trace"
    __table_args__ = (
        one_of("agent", TRACE_AGENTS, "agent"),
        UniqueConstraint("incident_id", "seq"),
    )

    id: Mapped[int] = _pk()
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    ts: Mapped[datetime] = mapped_column(default=utcnow)
    agent: Mapped[str] = mapped_column(String(16))
    step: Mapped[str] = mapped_column(String(TRACE_STEP_LEN))
    input_summary: Mapped[str] = mapped_column(Text, default="")
    output_summary: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[float] = mapped_column(Float, default=0.0)
    model: Mapped[str | None] = mapped_column(String(64))
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)


__all__ = [
    "NAMING_CONVENTION",
    "Action",
    "ActionPlan",
    "AgentTrace",
    "Anomaly",
    "Approval",
    "AuditLog",
    "Base",
    "Deployment",
    "EvalRun",
    "Evidence",
    "Hypothesis",
    "Incident",
    "IncidentAnomaly",
    "IncidentEvent",
    "KBEntry",
    "LLMCall",
    "Service",
    "Setting",
    "UTCDateTime",
    "Verification",
]
