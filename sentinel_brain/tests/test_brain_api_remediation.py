"""Phase 5 REST API: approvals, actions, autonomy settings, deploy, audit and the health fields.

Reads go through a real `RemediationRepo` on SQLite; the remediation service and the audit reader
are fakes, so these tests pin the HTTP contract (docs/API.md) and the error mapping only.
"""

from __future__ import annotations

import asyncio
import builtins
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from sentinel_brain.api import health as health_module
from sentinel_brain.api.actions import router as actions_router
from sentinel_brain.api.approvals import router as approvals_router
from sentinel_brain.api.audit import router as audit_router
from sentinel_brain.api.auth import User, issue_token
from sentinel_brain.api.deploy import router as deploy_router
from sentinel_brain.api.errors import install_error_handlers
from sentinel_brain.api.health import router as health_router
from sentinel_brain.api.settings import router as settings_router
from sentinel_brain.api.state import AppState
from sentinel_brain.db.remediation_repo import RemediationRepo
from sentinel_brain.policy.model import (
    GENESIS_HASH,
    ActionRow,
    ApprovalConflict,
    ApprovalDecision,
    ApprovalRow,
    AuditEntry,
    AuditVerification,
    AutonomyMode,
    AutonomySetting,
    Decision,
    DeploymentRecord,
    ExecutorError,
    PolicyDenied,
    UndoConflict,
)
from sentinel_brain.tests.brain_api_support import make_state
from sentinel_brain.tests.remediation_support import (
    action_with_approval,
    add_incident,
    at,
    migrated_sessionmaker,
)

APPROVAL_KEYS = {
    "id",
    "incident_id",
    "action_id",
    "status",
    "requested_at",
    "expires_at",
    "card",
    "decided_by",
    "decision",
    "reason",
    "decided_at",
}
ACTION_KEYS = {
    "id",
    "incident_id",
    "plan_id",
    "action_id",
    "params",
    "risk_tier",
    "ticket_id",
    "idempotency_key",
    "state",
    "origin",
    "started_at",
    "finished_at",
    "result",
    "undo_of",
}


@dataclass
class FakeRemediation:
    """`RemediationService` stand-in: records calls, answers with canned rows or errors."""

    repo: RemediationRepo | None = None
    decide_error: Exception | None = None
    deploy_error: Exception | None = None
    undo_error: Exception | None = None
    executor: str | Exception = "ok"
    mode: AutonomyMode = "auto"
    calls: list[tuple[Any, ...]] = field(default_factory=list)

    async def decide(
        self, approval_pk: int, decision: ApprovalDecision, reason: str, user: str
    ) -> ApprovalRow:
        self.calls.append(("decide", approval_pk, decision, reason, user))
        if self.decide_error is not None:
            raise self.decide_error
        assert self.repo is not None
        return await self.repo.decide_approval(approval_pk, decision, reason, user, at(30))

    async def deploy(
        self, service: str, version: str, user: str, *, deployed_at: datetime | None = None
    ) -> DeploymentRecord:
        self.calls.append(("deploy", service, version, user))
        if self.deploy_error is not None:
            raise self.deploy_error
        return DeploymentRecord(
            id=6,
            service=service,
            version=version,
            image=f"shoplite:{version}",
            deployed_at=at(2),
            status="active",
            known_good=False,
        )

    async def autonomy(self) -> AutonomySetting:
        return AutonomySetting(mode=self.mode, updated_by="system", updated_at=at(0))

    async def set_autonomy(self, mode: AutonomyMode, user: str) -> AutonomySetting:
        self.calls.append(("set_autonomy", mode, user))
        self.mode = mode
        return AutonomySetting(mode=mode, updated_by=user, updated_at=at(9))

    async def executor_status(self) -> str:
        if isinstance(self.executor, Exception):
            raise self.executor
        if self.executor == "slow":
            await asyncio.sleep(5)
        return self.executor

    async def undo(self, action_pk: int, reason: str, user: str) -> ActionRow:
        """Records the inverse (`scale_in` for anything) as an approved operator action."""
        self.calls.append(("undo", action_pk, reason, user))
        if self.undo_error is not None:
            raise self.undo_error
        assert self.repo is not None
        original = await self.repo.get_action(action_pk)
        if original is None:
            raise LookupError(f"action {action_pk} not found")
        return await self.repo.create_action(
            incident_id=original.incident_id,
            plan_id=None,
            action_id="scale_in",
            params=dict(original.params),
            risk_tier="T1",
            origin="operator",
            idempotency_key=f"UNDO:{action_pk}",
            state="approved",
            ts=at(40),
            undo_of=action_pk,
        )


@dataclass
class FakeAudit:
    entries: builtins.list[AuditEntry] = field(default_factory=builtins.list)
    calls: builtins.list[tuple[int, int]] = field(default_factory=builtins.list)

    async def list(
        self, limit: int = 100, after_seq: int = 0
    ) -> tuple[builtins.list[AuditEntry], int]:
        self.calls.append((limit, after_seq))
        return [e for e in self.entries if e.seq > after_seq][:limit], len(self.entries)

    async def verify(self) -> AuditVerification:
        return AuditVerification(
            intact=True, entries=len(self.entries), first_bad_seq=None, checked_at=at(60)
        )


@dataclass
class Env:
    client: httpx.AsyncClient
    state: AppState
    repo: RemediationRepo
    remediation: FakeRemediation
    audit: FakeAudit
    incident: int


def make_app(state: AppState) -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    for router in (
        health_router,
        approvals_router,
        actions_router,
        settings_router,
        deploy_router,
        audit_router,
    ):
        app.include_router(router)
    app.state.sentinel = state
    return app


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with migrated_sessionmaker(tmp_path) as sm:
        repo = RemediationRepo(sm)
        remediation = FakeRemediation(repo=repo)
        audit = FakeAudit(
            [
                AuditEntry(1, at(0), "monitor", "anomaly.detected", {"a": 1}, GENESIS_HASH, "h1"),
                AuditEntry(2, at(1), "user:admin", "approval.decided", {}, "h1", "h2"),
            ]
        )
        state = make_state()
        state.remediation = remediation
        state.remediation_store = repo
        state.audit = audit
        incident = await add_incident(sm)
        transport = httpx.ASGITransport(app=make_app(state))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield Env(client, state, repo, remediation, audit, incident)


# ---- approvals ---------------------------------------------------------------------------------


async def test_list_approvals_shape_and_pending_filter(env: Env) -> None:
    await action_with_approval(env.repo, env.incident, "k1")
    await action_with_approval(env.repo, env.incident, "k2")
    await env.repo.decide_approval(1, "reject", "not now", "admin", at(5))

    r = await env.client.get("/api/approvals", params={"pending": "true"})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert set(item) == APPROVAL_KEYS
    assert item == {
        "id": "APR-0002",
        "incident_id": "INC-0001",
        "action_id": "ACT-0002",
        "status": "pending",
        "requested_at": "2026-12-05T10:00:00Z",
        "expires_at": "2026-12-05T10:10:00Z",
        "card": {"what": {"action_id": "rollback_deployment"}, "risk_tier": "T2"},
        "decided_by": None,
        "decision": None,
        "reason": None,
        "decided_at": None,
    }
    everything = (await env.client.get("/api/approvals")).json()
    assert everything["total"] == 2
    assert [i["id"] for i in everything["items"]] == ["APR-0002", "APR-0001"]
    decided = everything["items"][1]
    assert (decided["status"], decided["decision"], decided["decided_at"]) == (
        "rejected",
        "reject",
        "2026-12-05T10:00:05Z",
    )
    paged = (await env.client.get("/api/approvals", params={"limit": 1, "offset": 1})).json()
    assert paged["total"] == 2 and [i["id"] for i in paged["items"]] == ["APR-0001"]


async def test_get_approval_by_id(env: Env) -> None:
    await action_with_approval(env.repo, env.incident, "k1")
    r = await env.client.get("/api/approvals/APR-0001")
    assert r.status_code == 200 and r.json()["id"] == "APR-0001"
    for missing in ("APR-0099", "INC-0001", "nope"):
        r = await env.client.get(f"/api/approvals/{missing}")
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


async def test_decide_approval(env: Env) -> None:
    await action_with_approval(env.repo, env.incident, "k1")
    r = await env.client.post(
        "/api/approvals/APR-0001", json={"decision": "approve", "reason": "  deploy timing  "}
    )
    assert r.status_code == 200
    body = r.json()
    assert (body["status"], body["decision"], body["reason"], body["decided_by"]) == (
        "approved",
        "approve",
        "deploy timing",
        "admin",
    )
    assert env.remediation.calls == [("decide", 1, "approve", "deploy timing", "admin")]
    again = await env.client.post(
        "/api/approvals/APR-0001", json={"decision": "reject", "reason": "changed my mind"}
    )
    assert again.status_code == 409 and again.json()["error"]["code"] == "already_decided"


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (
            ApprovalConflict("already_decided", "approval 1 is already approved"),
            409,
            "already_decided",
        ),
        (ApprovalConflict("approval_expired", "approval 1 expired"), 410, "approval_expired"),
        (LookupError("approval 1 not found"), 404, "not_found"),
    ],
)
async def test_decide_errors(env: Env, error: Exception, status: int, code: str) -> None:
    env.remediation.decide_error = error
    r = await env.client.post(
        "/api/approvals/APR-0001", json={"decision": "approve", "reason": "looks right"}
    )
    assert r.status_code == status
    assert r.json()["error"]["code"] == code


@pytest.mark.parametrize(
    "body",
    [
        {"decision": "approve", "reason": "ok"},
        {"decision": "approve", "reason": "    abc    "},
        {"decision": "approve", "reason": "x" * 501},
        {"decision": "maybe", "reason": "looks right"},
        {"decision": "approve"},
    ],
)
async def test_decide_validates_the_body(env: Env, body: dict[str, Any]) -> None:
    r = await env.client.post("/api/approvals/APR-0001", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    assert env.remediation.calls == []


async def test_reason_of_500_chars_is_accepted(env: Env) -> None:
    await action_with_approval(env.repo, env.incident, "k1")
    r = await env.client.post(
        "/api/approvals/APR-0001", json={"decision": "reject", "reason": "x" * 500}
    )
    assert r.status_code == 200


async def test_503_when_components_are_not_wired(env: Env) -> None:
    env.state.remediation = None
    env.state.remediation_store = None
    env.state.audit = None
    for method, path, body in [
        ("GET", "/api/approvals", None),
        ("GET", "/api/approvals/APR-0001", None),
        ("POST", "/api/approvals/APR-0001", {"decision": "approve", "reason": "looks right"}),
        ("GET", "/api/actions", None),
        ("POST", "/api/actions/ACT-0001/undo", {"reason": "made it worse"}),
        ("GET", "/api/settings/autonomy", None),
        ("PUT", "/api/settings/autonomy", {"mode": "off"}),
        ("POST", "/api/deploy", {"service": "payments", "version": "v2"}),
        ("GET", "/api/audit", None),
        ("GET", "/api/audit/verify", None),
    ]:
        r = await env.client.request(method, path, json=body)
        assert r.status_code == 503, (method, path)
        assert r.json()["error"]["code"] == "dependency_unavailable"


# ---- actions -----------------------------------------------------------------------------------


async def test_list_actions_shape_and_filters(env: Env) -> None:
    plan = await env.repo.create_plan(env.incident, None, [], "T1", "auto", [], [], None, at(0))
    a = await env.repo.create_action(
        incident_id=env.incident,
        plan_id=plan.id,
        action_id="restart_service",
        params={"service": "orders"},
        risk_tier="T1",
        origin="planner",
        idempotency_key="INC-0001:PLAN-0001:0",
        state="pending",
        ts=at(0),
    )
    await env.repo.update_action(
        a.id,
        state="succeeded",
        ticket_id="TKT-6f1c2a9e",
        started_at=at(1),
        finished_at=at(3),
        result={"container": "sentinel-orders-1"},
    )
    await env.repo.create_action(
        incident_id=None,
        plan_id=None,
        action_id="deploy",
        params={"service": "payments", "version": "v2"},
        risk_tier="T2",
        origin="operator",
        idempotency_key="deploy:1",
        state="failed",
        ts=at(5),
    )

    body = (await env.client.get("/api/actions")).json()
    assert body["total"] == 2
    deploy, restart = body["items"]
    assert set(restart) == ACTION_KEYS
    assert restart == {
        "id": "ACT-0001",
        "incident_id": "INC-0001",
        "plan_id": "PLAN-0001",
        "action_id": "restart_service",
        "params": {"service": "orders"},
        "risk_tier": "T1",
        "ticket_id": "TKT-6f1c2a9e",
        "idempotency_key": "INC-0001:PLAN-0001:0",
        "state": "succeeded",
        "origin": "planner",
        "started_at": "2026-12-05T10:00:01Z",
        "finished_at": "2026-12-05T10:00:03Z",
        "result": {"container": "sentinel-orders-1"},
        "undo_of": None,
    }
    assert (deploy["incident_id"], deploy["plan_id"], deploy["origin"]) == (None, None, "operator")

    by_incident = (await env.client.get("/api/actions?incident_id=INC-0001")).json()
    assert [i["id"] for i in by_incident["items"]] == ["ACT-0001"]
    by_state = (await env.client.get("/api/actions?state=failed")).json()
    assert [i["id"] for i in by_state["items"]] == ["ACT-0002"]
    for bad in ("state=bogus", "incident_id=APR-0001", "limit=0", "limit=501"):
        r = await env.client.get(f"/api/actions?{bad}")
        assert r.status_code in (400, 422), bad


async def _succeeded_scale_out(env: Env) -> int:
    a = await env.repo.create_action(
        incident_id=env.incident,
        plan_id=None,
        action_id="scale_out",
        params={"service": "orders"},
        risk_tier="T1",
        origin="planner",
        idempotency_key="INC-0001:scale",
        state="pending",
        ts=at(0),
    )
    await env.repo.update_action(a.id, state="succeeded", finished_at=at(3))
    return a.id


async def test_undo_202_returns_the_new_action(env: Env) -> None:
    pk = await _succeeded_scale_out(env)
    r = await env.client.post("/api/actions/ACT-0001/undo", json={"reason": "  made it worse  "})
    assert r.status_code == 202
    body = r.json()
    assert set(body) == ACTION_KEYS
    assert (body["id"], body["action_id"], body["origin"], body["undo_of"], body["state"]) == (
        "ACT-0002",
        "scale_in",
        "operator",
        "ACT-0001",
        "approved",
    )
    assert body["incident_id"] == "INC-0001"
    assert env.remediation.calls == [("undo", pk, "made it worse", "admin")]
    listed = (await env.client.get("/api/actions?incident_id=INC-0001")).json()
    assert [i["id"] for i in listed["items"]] == ["ACT-0002", "ACT-0001"]


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (UndoConflict("action ACT-0001 is not succeeded"), 409, "conflict"),
        (UndoConflict(), 409, "conflict"),
        (LookupError("action 1 not found"), 404, "not_found"),
        (
            PolicyDenied(
                Decision(
                    outcome="deny",
                    tier="T1",
                    action_id="scale_in",
                    params={},
                    reasons=("scale_in cooldown active",),
                )
            ),
            403,
            "policy_denied",
        ),
        (ExecutorError("unavailable", "executor unreachable"), 503, "dependency_unavailable"),
    ],
)
async def test_undo_errors(env: Env, error: Exception, status: int, code: str) -> None:
    env.remediation.undo_error = error
    r = await env.client.post("/api/actions/ACT-0001/undo", json={"reason": "made it worse"})
    assert r.status_code == status
    err = r.json()["error"]
    assert err["code"] == code and err["message"]
    if code == "policy_denied":
        assert err["details"]["reasons"] == ["scale_in cooldown active"]


async def test_undo_unknown_action_404(env: Env) -> None:
    for missing in ("ACT-0099", "APR-0001", "nope"):
        r = await env.client.post(f"/api/actions/{missing}/undo", json={"reason": "made it worse"})
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", missing


@pytest.mark.parametrize(
    "body", [{}, {"reason": "abc"}, {"reason": "   abcd   "}, {"reason": "x" * 501}]
)
async def test_undo_validates_the_reason(env: Env, body: dict[str, Any]) -> None:
    r = await env.client.post("/api/actions/ACT-0001/undo", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"
    assert env.remediation.calls == []


async def test_undo_needs_operator_when_auth_is_on(env: Env) -> None:
    await _succeeded_scale_out(env)
    password = "pw-for-tests"  # noqa: S105 - test fixture
    env.state.settings = replace(env.state.settings, jwt_secret="s" * 40, admin_password=password)

    def headers(role: str) -> dict[str, str]:
        token = issue_token(env.state.settings, User("ops", role))  # type: ignore[arg-type]
        return {"Authorization": f"Bearer {token}"}

    body = {"reason": "made it worse"}
    r = await env.client.post("/api/actions/ACT-0001/undo", json=body)
    assert r.status_code == 401
    r = await env.client.post("/api/actions/ACT-0001/undo", json=body, headers=headers("viewer"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert env.remediation.calls == []
    r = await env.client.post("/api/actions/ACT-0001/undo", json=body, headers=headers("operator"))
    assert r.status_code == 202 and r.json()["undo_of"] == "ACT-0001"
    assert env.remediation.calls == [("undo", 1, "made it worse", "ops")]


# ---- settings ----------------------------------------------------------------------------------


async def test_get_and_put_autonomy(env: Env) -> None:
    r = await env.client.get("/api/settings/autonomy")
    assert r.json() == {
        "mode": "auto",
        "updated_by": "system",
        "updated_at": "2026-12-05T10:00:00Z",
    }
    r = await env.client.put("/api/settings/autonomy", json={"mode": "suggest"})
    assert r.status_code == 200
    assert r.json() == {
        "mode": "suggest",
        "updated_by": "admin",
        "updated_at": "2026-12-05T10:00:09Z",
    }
    assert env.remediation.calls == [("set_autonomy", "suggest", "admin")]
    assert (await env.client.get("/api/settings/autonomy")).json()["mode"] == "suggest"
    bad = await env.client.put("/api/settings/autonomy", json={"mode": "yolo"})
    assert bad.status_code == 422


async def test_put_autonomy_needs_admin_when_auth_is_on(env: Env) -> None:
    password = "pw-for-tests"  # noqa: S105 - test fixture
    env.state.settings = replace(env.state.settings, jwt_secret="s" * 40, admin_password=password)

    def headers(role: str) -> dict[str, str]:
        token = issue_token(env.state.settings, User("ops", role))  # type: ignore[arg-type]
        return {"Authorization": f"Bearer {token}"}

    r = await env.client.put(
        "/api/settings/autonomy", json={"mode": "off"}, headers=headers("operator")
    )
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    r = await env.client.get("/api/settings/autonomy", headers=headers("viewer"))
    assert r.status_code == 200
    r = await env.client.put(
        "/api/settings/autonomy", json={"mode": "off"}, headers=headers("admin")
    )
    assert r.status_code == 200 and r.json()["updated_by"] == "ops"
    # deploy needs operator
    r = await env.client.post(
        "/api/deploy", json={"service": "payments", "version": "v2"}, headers=headers("viewer")
    )
    assert r.status_code == 403
    assert (await env.client.get("/api/audit")).status_code == 401


# ---- deploy ------------------------------------------------------------------------------------


async def test_deploy_202(env: Env) -> None:
    r = await env.client.post("/api/deploy", json={"service": "payments", "version": "v2"})
    assert r.status_code == 202
    assert r.json() == {
        "deployment": {
            "id": "DEP-0006",
            "service": "payments",
            "version": "v2",
            "image": "shoplite:v2",
            "deployed_at": "2026-12-05T10:00:02Z",
            "status": "active",
            "known_good": False,
        }
    }
    assert env.remediation.calls == [("deploy", "payments", "v2", "admin")]


async def test_deploy_policy_denied_403(env: Env) -> None:
    decision = Decision(
        outcome="deny",
        tier="T2",
        action_id="deploy",
        params={},
        reasons=("version v9 is unknown", "deploy cooldown active"),
    )
    env.remediation.deploy_error = PolicyDenied(decision)
    r = await env.client.post("/api/deploy", json={"service": "payments", "version": "v9"})
    assert r.status_code == 403
    err = r.json()["error"]
    assert err["code"] == "policy_denied"
    assert err["message"] == "version v9 is unknown; deploy cooldown active"
    assert err["details"]["reasons"] == ["version v9 is unknown", "deploy cooldown active"]


async def test_deploy_executor_error_503(env: Env) -> None:
    env.remediation.deploy_error = ExecutorError(
        "unavailable", "executor unreachable: ConnectError"
    )
    r = await env.client.post("/api/deploy", json={"service": "payments", "version": "v2"})
    assert r.status_code == 503
    err = r.json()["error"]
    assert err["code"] == "dependency_unavailable"
    assert err["details"]["code"] == "unavailable" and err["details"]["component"] == "executor"


@pytest.mark.parametrize(
    "body",
    [
        {"service": "payments"},
        {"service": "Pay ments", "version": "v2"},
        {"service": "payments", "version": "v2; rm -rf /"},
        {"service": "payments", "version": ""},
    ],
)
async def test_deploy_validates_the_body(env: Env, body: Mapping[str, str]) -> None:
    r = await env.client.post("/api/deploy", json=dict(body))
    assert r.status_code == 422
    assert env.remediation.calls == []


# ---- audit -------------------------------------------------------------------------------------


async def test_audit_list_and_verify(env: Env) -> None:
    r = await env.client.get("/api/audit")
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    assert body["items"][0] == {
        "seq": 1,
        "ts": "2026-12-05T10:00:00.000000Z",  # hashed form (microseconds)
        "actor": "monitor",
        "event": "anomaly.detected",
        "payload": {"a": 1},
        "prev_hash": GENESIS_HASH,
        "hash": "h1",
    }
    r = await env.client.get("/api/audit", params={"limit": 1, "after_seq": 1})
    assert [i["seq"] for i in r.json()["items"]] == [2] and r.json()["total"] == 2
    assert env.audit.calls == [(100, 0), (1, 1)]
    assert (await env.client.get("/api/audit?after_seq=-1")).status_code == 422
    v = (await env.client.get("/api/audit/verify")).json()
    assert v == {
        "intact": True,
        "entries": 2,
        "first_bad_seq": None,
        "checked_at": "2026-12-05T10:01:00Z",
    }


# ---- health ------------------------------------------------------------------------------------


async def test_health_reports_executor_and_autonomy(env: Env) -> None:
    env.remediation.mode = "suggest"
    body = (await env.client.get("/api/health")).json()
    assert body["components"]["executor"] == "ok"
    assert body["autonomy_mode"] == "suggest"
    assert body["status"] == "ok"

    env.remediation.executor = "disabled"
    body = (await env.client.get("/api/health")).json()
    assert body["components"]["executor"] == "disabled" and body["status"] == "ok"

    env.remediation.executor = "down"
    body = (await env.client.get("/api/health")).json()
    assert body["components"]["executor"] == "down" and body["status"] == "degraded"

    env.remediation.executor = RuntimeError("boom")
    body = (await env.client.get("/api/health")).json()
    assert body["components"]["executor"] == "unknown" and body["status"] == "ok"


async def test_health_slow_executor_counts_as_down(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(health_module, "HEALTH_CALL_TIMEOUT_S", 0.05)
    env.remediation.executor = "slow"
    body = (await env.client.get("/api/health")).json()
    assert body["components"]["executor"] == "down"


async def test_health_without_remediation_uses_settings(env: Env) -> None:
    env.state.remediation = None
    env.state.settings = replace(env.state.settings, autonomy_mode="off")
    body = (await env.client.get("/api/health")).json()
    assert body["components"]["executor"] == "unknown"
    assert body["autonomy_mode"] == "off"
    assert body["status"] == "ok"
