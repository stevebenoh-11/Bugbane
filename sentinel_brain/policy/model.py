"""Phase 5 contracts: action catalog ids, policy decisions, tickets, executor client, audit sink,
remediation store rows and the remediation service the API calls (BUILD_PLAN 8.6, 8.11).

Owners: policy engine + tickets + audit (`policy/engine.py`, `policy/catalog.py`,
`policy/tickets.py`, `audit/log.py`); remediation store + API (`db/remediation_repo.py`,
`api/*`); orchestration (`agents/remediation.py`, `policy/executor_client.py`).
Only this module is shared; change it together with every user.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal, Protocol

# ---------- catalog ----------
ActionName = Literal[
    "restart_service",
    "scale_out",
    "scale_in",
    "increase_memory_limit",
    "isolate_service",
    "unisolate_service",
    "rollback_deployment",
    "flush_cache",
    "notify_oncall",
    "deploy",  # operator-only (POST /api/deploy); never proposed by the planner/LLM
]
ACTION_NAMES: Final[tuple[ActionName, ...]] = (
    "restart_service",
    "scale_out",
    "scale_in",
    "increase_memory_limit",
    "isolate_service",
    "unisolate_service",
    "rollback_deployment",
    "flush_cache",
    "notify_oncall",
    "deploy",
)
Tier = Literal["T0", "T1", "T2", "T3"]
Outcome = Literal["auto", "approval", "deny"]
AutonomyMode = Literal["off", "suggest", "auto"]
Origin = Literal["planner", "operator"]
ActionState = Literal["pending", "approved", "executing", "succeeded", "failed", "undone", "denied"]
ApprovalStatus = Literal["pending", "approved", "rejected", "expired"]
ApprovalDecision = Literal["approve", "reject"]
ExecStatus = Literal["succeeded", "failed", "duplicate"]
# Security events the policy raises (docs/API.md GET /api/security/events `kind`).
PolicySecurityKind = Literal["policy_denial", "unknown_action", "ticket_rejected"]


# ---------- policy ----------
@dataclass(frozen=True, slots=True)
class Proposal:
    """One catalog action somebody wants to run. `params` is untrusted until the engine validates
    it against the action's Pydantic model."""

    action_id: str
    params: Mapping[str, Any]
    incident_id: int | None
    origin: Origin = "planner"
    hypothesis_id: int | None = None


@dataclass(frozen=True, slots=True)
class DeploymentRecord:
    id: int
    service: str
    version: str
    image: str
    deployed_at: datetime
    status: Literal["active", "rolled_back"]
    known_good: bool


@dataclass(frozen=True, slots=True)
class RecentAction:
    """A ledger row the engine needs for cooldowns, rate limits and attempt caps."""

    action_id: str
    service: str | None
    incident_id: int | None
    state: ActionState
    at: datetime  # finished_at, else started_at, else created_at


@dataclass(frozen=True, slots=True)
class PolicyContext:
    autonomy_mode: AutonomyMode
    now: datetime
    confidence: float | None = None  # top hypothesis final confidence (None: no RCA)
    security_flag: bool = False  # incident evidence has quarantined telemetry
    attempts: int = 0  # remediation attempts already made on this incident
    managed_services: frozenset[str] = frozenset()  # services with sentinel.managed=true
    replicas: Mapping[str, int] = field(default_factory=dict)  # running containers per service
    current_versions: Mapping[str, str] = field(default_factory=dict)  # service -> running version
    deployments: Sequence[DeploymentRecord] = ()
    recent_actions: Sequence[RecentAction] = ()


@dataclass(frozen=True, slots=True)
class Decision:
    outcome: Outcome
    tier: Tier
    action_id: str
    params: Mapping[str, Any]  # validated + normalized (defaults filled); {} when invalid
    reasons: tuple[str, ...]  # human-readable, shown on the approval card / audit
    reversible_by: str | None = None  # inverse catalog action (rollback plan)
    security_event: PolicySecurityKind | None = None  # set on unknown/forbidden/out-of-policy


class PolicyEngine(Protocol):
    def evaluate(self, proposal: Proposal, ctx: PolicyContext) -> Decision: ...

    def tier_of(self, action_id: str) -> Tier: ...


# ---------- tickets (docs/API.md "Executor") ----------
@dataclass(frozen=True, slots=True)
class Ticket:
    ticket_id: str  # "TKT-" + 8+ hex chars
    action_id: str
    params: Mapping[str, Any]
    incident_id: str | None  # "INC-0004" (API id form) or None for operator actions
    idempotency_key: str
    origin: Origin
    issued_at: str  # ISO-8601 UTC "...Z"
    expires_at: str

    def as_json(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "action_id": self.action_id,
            "params": dict(self.params),
            "incident_id": self.incident_id,
            "idempotency_key": self.idempotency_key,
            "origin": self.origin,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
        }


# ---------- executor client ----------
@dataclass(frozen=True, slots=True)
class ExecResult:
    ticket_id: str
    idempotency_key: str
    status: ExecStatus
    result: Mapping[str, Any]
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class Change:
    target: str
    field: str
    before: Any
    after: Any


@dataclass(frozen=True, slots=True)
class Simulation:
    action_id: str
    changes: tuple[Change, ...]
    warnings: tuple[str, ...] = ()

    def as_json(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "changes": [
                {"target": c.target, "field": c.field, "before": c.before, "after": c.after}
                for c in self.changes
            ],
            "warnings": list(self.warnings),
        }


class ExecutorError(Exception):
    """The executor refused or could not be reached. `code` is the executor's error code
    (`bad_signature`, `ticket_expired`, `unmanaged_target`, `validation_error`) or `unavailable`."""

    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class ExecutorClient(Protocol):
    async def execute(self, ticket: Ticket) -> ExecResult: ...

    async def simulate(self, ticket: Ticket) -> Simulation: ...

    async def health(self) -> str: ...  # "ok" | "down"

    async def aclose(self) -> None: ...


# ---------- audit (BUILD_PLAN 8.11, D-011) ----------
GENESIS_HASH: Final = "0" * 64


@dataclass(frozen=True, slots=True)
class AuditEntry:
    seq: int
    ts: datetime
    actor: str  # agent name, "policy", "executor", "system" or "user:<name>"
    event: str  # e.g. "policy.decision", "approval.decided", "action.executed"
    payload: Mapping[str, Any]
    prev_hash: str
    hash: str


@dataclass(frozen=True, slots=True)
class AuditVerification:
    intact: bool
    entries: int
    first_bad_seq: int | None
    checked_at: datetime


class AuditSink(Protocol):
    async def append(
        self, actor: str, event: str, payload: Mapping[str, Any], ts: datetime | None = None
    ) -> AuditEntry: ...


class AuditReader(Protocol):
    async def list(self, limit: int = 100, after_seq: int = 0) -> tuple[list[AuditEntry], int]:
        """Entries with seq > after_seq, oldest first; total = all entries."""
        ...

    async def verify(self) -> AuditVerification: ...


# ---------- remediation store (rows the API serializes) ----------
@dataclass(frozen=True, slots=True)
class PlanRow:
    id: int
    incident_id: int
    hypothesis_id: int | None
    steps: Sequence[Mapping[str, Any]]  # [{"action_id", "params", "tier", "reason"}]
    risk_tier: Tier
    policy_decision: Outcome | None
    policy_reasons: Sequence[str]
    success_criteria: Sequence[Mapping[str, Any]]
    simulation: Mapping[str, Any] | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ActionRow:
    id: int
    incident_id: int | None
    plan_id: int | None
    action_id: str
    params: Mapping[str, Any]
    risk_tier: Tier | None
    origin: Origin
    undo_of: int | None
    ticket_id: str | None
    idempotency_key: str
    state: ActionState
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    result: Mapping[str, Any] | None


@dataclass(frozen=True, slots=True)
class ApprovalRow:
    id: int
    incident_id: int
    action_pk: int
    status: ApprovalStatus
    card: Mapping[str, Any]  # docs/API.md approval `card`
    requested_at: datetime
    expires_at: datetime
    decided_by: str | None
    decision: ApprovalDecision | None
    reason: str | None
    decided_at: datetime | None


@dataclass(frozen=True, slots=True)
class AutonomySetting:
    mode: AutonomyMode
    updated_by: str
    updated_at: datetime


class ApprovalConflict(Exception):
    """Deciding an approval that is not pending. `code`: `already_decided` (409) or
    `approval_expired` (410)."""

    def __init__(self, code: Literal["already_decided", "approval_expired"], message: str) -> None:
        super().__init__(message)
        self.code = code


class RemediationStore(Protocol):
    # plans and the action ledger
    async def create_plan(
        self,
        incident_id: int,
        hypothesis_id: int | None,
        steps: Sequence[Mapping[str, Any]],
        risk_tier: Tier,
        policy_decision: Outcome | None,
        policy_reasons: Sequence[str],
        success_criteria: Sequence[Mapping[str, Any]],
        simulation: Mapping[str, Any] | None,
        ts: datetime,
    ) -> PlanRow: ...

    async def create_action(
        self,
        *,
        incident_id: int | None,
        plan_id: int | None,
        action_id: str,
        params: Mapping[str, Any],
        risk_tier: Tier | None,
        origin: Origin,
        idempotency_key: str,
        state: ActionState,
        ts: datetime,
        undo_of: int | None = None,
    ) -> ActionRow:
        """Insert a ledger row; an existing `idempotency_key` returns that row unchanged."""
        ...

    async def update_action(
        self,
        action_pk: int,
        *,
        state: ActionState,
        ticket_id: str | None = None,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        result: Mapping[str, Any] | None = None,
    ) -> ActionRow: ...

    async def get_action(self, action_pk: int) -> ActionRow | None: ...

    async def list_actions(
        self,
        incident_id: int | None = None,
        state: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[ActionRow], int]: ...

    async def recent_actions(self, since: datetime) -> list[RecentAction]:
        """Ledger rows created at/after `since`; `service` = params["service"] when present."""
        ...

    # approvals
    async def create_approval(
        self,
        incident_id: int,
        action_pk: int,
        card: Mapping[str, Any],
        requested_at: datetime,
        expires_at: datetime,
    ) -> ApprovalRow: ...

    async def get_approval(self, approval_pk: int) -> ApprovalRow | None: ...

    async def list_approvals(
        self, pending: bool | None = None, limit: int = 50, offset: int = 0
    ) -> tuple[list[ApprovalRow], int]: ...

    async def decide_approval(
        self,
        approval_pk: int,
        decision: ApprovalDecision,
        reason: str,
        decided_by: str,
        ts: datetime,
    ) -> ApprovalRow:
        """pending -> approved | rejected. Raises ApprovalConflict (`approval_expired` when
        `ts >= expires_at`, the row is then marked expired) or LookupError."""
        ...

    async def expire_due(self, now: datetime) -> list[ApprovalRow]:
        """Mark every pending approval with expires_at <= now as expired; return them."""
        ...

    # deployments
    async def deployments(self, service: str | None = None) -> list[DeploymentRecord]:
        """Newest first."""
        ...

    async def add_deployment(
        self, service: str, version: str, image: str, ts: datetime, known_good: bool = False
    ) -> DeploymentRecord:
        """New `active` row; the service's previous active row becomes `rolled_back` when the
        new version is older/known-good (a rollback), else stays in history as `rolled_back`
        too: exactly one active row per service."""
        ...

    async def seed_deployments(
        self, versions: Mapping[str, str], image_for: Mapping[str, str], ts: datetime
    ) -> int:
        """For each service without any deployment row, insert its running version as active and
        known_good (the stack's starting state). Returns rows written."""
        ...

    # settings
    async def get_autonomy(self) -> AutonomySetting | None: ...

    async def set_autonomy(self, mode: AutonomyMode, by: str, ts: datetime) -> AutonomySetting: ...

    # incident fields used by remediation
    async def incident_attempts(self, incident_id: int) -> int: ...

    async def bump_attempts(self, incident_id: int) -> int: ...

    async def set_security_flag(self, incident_id: int, flag: bool) -> None: ...


# ---------- the service the API calls (implemented by agents/remediation.py) ----------
class RemediationService(Protocol):
    async def decide(
        self, approval_pk: int, decision: ApprovalDecision, reason: str, user: str
    ) -> ApprovalRow:
        """Record the decision (raises ApprovalConflict / LookupError), audit it, and on approve
        execute the action in the background (the response does not wait for the executor)."""
        ...

    async def deploy(
        self, service: str, version: str, user: str, *, deployed_at: datetime | None = None
    ) -> DeploymentRecord:
        """Operator deploy through a signed operator ticket. Raises PolicyDenied (403
        `policy_denied`) or ExecutorError (503). `deployed_at` backdates the deploy (container
        label `sentinel.deployed_at`, deployment row, change record): Chaos Lab S8."""
        ...

    async def autonomy(self) -> AutonomySetting: ...

    async def set_autonomy(self, mode: AutonomyMode, user: str) -> AutonomySetting: ...

    async def executor_status(self) -> str: ...  # "ok" | "down" | "disabled"

    async def undo(self, action_pk: int, reason: str, user: str) -> ActionRow:
        """Phase 6: run the catalog's inverse of a succeeded action (operator origin, through the
        policy engine and a signed ticket); returns the new action (`undo_of` set) once it is
        recorded, executing in the background. Raises LookupError (404), UndoConflict (409: not
        reversible / not `succeeded` / already undone) or PolicyDenied (403)."""
        ...


class UndoConflict(Exception):
    """The action cannot be undone (409 `conflict`)."""


class PolicyDenied(Exception):
    def __init__(self, decision: Decision) -> None:
        super().__init__("; ".join(decision.reasons) or "denied by policy")
        self.decision = decision
