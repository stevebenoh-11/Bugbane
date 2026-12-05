"""Phase 6 incident API: detail `plans`/`actions`/`approvals`/`verifications`/`kb_match`/
`feedback`, POST feedback, GET report.md, GET /api/kb and WebSocket `verification.update`.

Real repos (incident, remediation, verification, KB) on one SQLite file; everything that touches
the async engine runs on the TestClient's event loop (`client.portal`).
"""

from __future__ import annotations

import builtins
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from anyio.from_thread import BlockingPortal
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel_brain.api import incidents as incidents_module
from sentinel_brain.api.auth import User, issue_token
from sentinel_brain.api.incidents import router as incidents_router
from sentinel_brain.api.kb import router as kb_router
from sentinel_brain.api.state import AppState
from sentinel_brain.bus import EventBus
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.db.migrate import upgrade_to_head
from sentinel_brain.db.remediation_repo import RemediationRepo
from sentinel_brain.db.session import create_engine, make_sessionmaker
from sentinel_brain.db.verification_repo import VerificationRepo, verification_out
from sentinel_brain.investigation.model import EvidenceDraft, TraceAgent, TraceStep
from sentinel_brain.kb.model import Fingerprint, KBMatch
from sentinel_brain.kb.repo import KBRepo, kb_match_out
from sentinel_brain.policy.model import AuditEntry, AuditVerification
from sentinel_brain.scribe.report import SECTIONS
from sentinel_brain.tests.brain_api_support import T0 as TELEMETRY_T0
from sentinel_brain.tests.brain_api_support import make_app, make_state
from sentinel_brain.tests.incidents_support import assessment, at, candidate, sqlite_url
from sentinel_brain.verification.model import Criterion, CriterionResult, VerificationResult

BUS_TS = TELEMETRY_T0 + timedelta(minutes=5)
NOW = at(600)
FP = Fingerprint(
    root_service="inventory",
    category="dependency_failure",
    signals=frozenset({"p95_ms"}),
    log_templates=frozenset(),
    had_recent_deploy=False,
)
PROGRESS: dict[str, Any] = {
    "criteria": [{"label": "inventory p95 <= 99.6 ms", "target": 99.6, "observed": 120.0,
                  "passed": False}],
    "samples": {"inventory.p95_ms": [["2026-12-05T10:25:35Z", 120.0]]},
    "elapsed_s": 12,
}  # fmt: skip


@dataclass
class Env:
    client: TestClient
    state: AppState
    repo: IncidentRepo
    remediation: RemediationRepo
    verifications: VerificationRepo
    kb: KBRepo
    bus: EventBus

    @property
    def portal(self) -> BlockingPortal:
        portal = self.client.portal
        assert portal is not None, "use the TestClient as a context manager"
        return portal


@dataclass
class RecordingAudit:
    """Audit log that is both a reader and a sink (like HashChainAuditLog)."""

    appended: builtins.list[tuple[str, str, dict[str, Any], datetime | None]]

    async def list(
        self, limit: int = 100, after_seq: int = 0
    ) -> tuple[builtins.list[AuditEntry], int]:
        return [], 0

    async def verify(self) -> AuditVerification:
        return AuditVerification(intact=True, entries=0, first_bad_seq=None, checked_at=NOW)

    async def append(
        self, actor: str, event: str, payload: Mapping[str, Any], ts: datetime | None = None
    ) -> None:
        self.appended.append((actor, event, dict(payload), ts))


def _app(state: AppState) -> FastAPI:
    app = make_app(state)
    app.include_router(incidents_router)
    app.include_router(kb_router)
    return app


async def _seed(env: Env) -> None:
    """INC-1 (inventory) with evidence incl. two KB matches, a plan, a succeeded action with a
    decided approval, a finished and a pending verification and three trace steps; INC-2 bare."""
    repo = env.repo
    a1 = await repo.open_anomaly(candidate("inventory", "p95_ms"), at(0))
    await repo.create_incident(assessment(), [a1.id], at(2), mttd_s=2.0)
    a2 = await repo.open_anomaly(candidate("payments", "error_rate"), at(5))
    await repo.create_incident(
        assessment(root="payments", affected=("payments",)), [a2.id], at(6), 1.0
    )

    old = await env.kb.record_outcome(FP, 1, "scale_out", False, at(1))
    entry = await env.kb.record_outcome(FP, 1, "restart_service", True, at(3))
    await repo.add_evidence(
        1,
        [
            EvidenceDraft("metric", "prometheus:p95_ms{service=inventory}", "inventory p95 900 ms",
                          {"values": {"p95_ms": 900.0}}),
            EvidenceDraft("kb", "kb:KB-0001", "older match",
                          {**kb_match_out(KBMatch(old, 0.8)), "values": {}}),
            EvidenceDraft("kb", "kb:KB-0002", "Seen before: INC-0001",
                          {**kb_match_out(KBMatch(entry, 0.92)), "values": {"x": 1},
                           "entities": ["inventory"]}),
        ],
        captured_at=at(10),
    )  # fmt: skip

    plan = await env.remediation.create_plan(
        1,
        None,
        [{"action_id": "restart_service", "params": {"service": "inventory"}, "tier": "T1",
          "reason": "clears the stuck pool"}],
        "T1",
        "approval",
        ["T1 action", "suggest mode"],
        [{"signal": "p95_ms", "op": "<=", "value": "1.2x baseline", "window_s": 60}],
        {"action_id": "restart_service", "changes": [], "warnings": []},
        at(20),
    )  # fmt: skip
    action = await env.remediation.create_action(
        incident_id=1,
        plan_id=plan.id,
        action_id="restart_service",
        params={"service": "inventory"},
        risk_tier="T1",
        origin="planner",
        idempotency_key="INC-0001:PLAN-0001:0",
        state="pending",
        ts=at(20),
    )
    approval = await env.remediation.create_approval(
        1, action.id, {"what": {"action_id": "restart_service"}}, at(20), at(620)
    )
    await env.remediation.decide_approval(approval.id, "approve", "looks right", "admin", at(25))
    await env.remediation.update_action(
        action.id, state="succeeded", ticket_id="TKT-1", started_at=at(26), finished_at=at(30)
    )

    crit = Criterion("inventory", "p95_ms", "<=", 99.6, "inventory p95 <= 99.6 ms")
    done = await env.verifications.start_verification(
        action.id, 60, [{"label": crit.label, "target": 99.6}], {"p95_ms": 900.0}, at(31)
    )
    await env.verifications.finish_verification(
        done.id,
        VerificationResult(
            outcome="success",
            criteria=(CriterionResult(crit, 84.2, True),),
            samples={"inventory.p95_ms": [("2026-12-05T10:16:35Z", 86.0)]},
            started_at=at(31),
            finished_at=at(91),
            reason="all criteria passed",
        ),
    )
    pending = await env.verifications.start_verification(
        action.id, 60, [{"label": crit.label, "target": 99.6}], {"p95_ms": 140.0}, at(95)
    )
    env.state.verification_progress[pending.id] = PROGRESS
    env.state.verification_progress[done.id] = {"criteria": [], "samples": {}}  # ignored

    agents: tuple[TraceAgent, ...] = ("investigator", "diagnoser", "planner")
    for i, agent in enumerate(agents):
        await repo.add_trace(1, TraceStep(agent, f"step{i}", "in", "out", 10.0, None, 5, 2), at(40))


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    url = sqlite_url(tmp_path)
    upgrade_to_head(url)
    engine: AsyncEngine = create_engine(url)
    sm = make_sessionmaker(engine)
    bus = EventBus(clock=lambda: BUS_TS)
    state = make_state(bus=bus)
    repo = IncidentRepo(sm)
    verifications = VerificationRepo(sm)
    kb = KBRepo(sm)
    state.repo = repo
    state.verifications = verifications
    state.kb = kb
    with TestClient(_app(state)) as client:
        env = Env(client, state, repo, RemediationRepo(sm), verifications, kb, bus)
        env.portal.call(_seed, env)
        try:
            yield env
        finally:
            env.portal.call(engine.dispose)


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(incidents_module, "utcnow", lambda: NOW)


def _with_auth(env: Env) -> None:
    password = "pw-for-tests"  # noqa: S105 - test fixture
    env.state.settings = replace(env.state.settings, jwt_secret="s" * 40, admin_password=password)


def _headers(env: Env, role: str) -> dict[str, str]:
    token = issue_token(env.state.settings, User("ops", role))  # type: ignore[arg-type]
    return {"Authorization": f"Bearer {token}"}


# --- incident detail ---------------------------------------------------------------------------


def test_detail_has_verifications_with_progress_overlay(env: Env) -> None:
    body = env.client.get("/api/incidents/INC-0001").json()
    done, pending = body["verifications"]
    assert done == {
        "id": "VER-0001",
        "action_id": "ACT-0001",
        "window_s": 60,
        "started_at": "2026-12-05T10:16:01Z",
        "finished_at": "2026-12-05T10:17:01Z",
        "criteria": [
            {"label": "inventory p95 <= 99.6 ms", "target": 99.6, "observed": 84.2, "passed": True}
        ],
        "samples": {"inventory.p95_ms": [["2026-12-05T10:16:35Z", 86.0]]},
        "pre_action": {"p95_ms": 900.0},
        "outcome": "success",
    }
    assert pending["outcome"] == "pending" and pending["finished_at"] is None
    assert pending["criteria"] == PROGRESS["criteria"]
    assert pending["samples"] == PROGRESS["samples"]
    assert pending["elapsed_s"] == 12

    env.state.verification_progress.clear()
    pending = env.client.get("/api/incidents/INC-0001").json()["verifications"][1]
    assert pending["criteria"] == [
        {"label": "inventory p95 <= 99.6 ms", "target": 99.6, "observed": None, "passed": None}
    ]
    assert pending["samples"] == {} and "elapsed_s" not in pending


def test_detail_kb_match_is_the_newest_kb_evidence(env: Env) -> None:
    body = env.client.get("/api/incidents/INC-0001").json()
    assert body["kb_match"] == {
        "entry_id": "KB-0002",
        "similarity": 0.92,
        "incident_id": "INC-0001",
        "action_id": "restart_service",
        "resolution_action_id": "restart_service",
        "success_count": 1,
        "failure_count": 0,
        "label": "Seen before: INC-0001, resolved by restart_service (success 1/1)",
    }
    assert [e["kind"] for e in body["evidence"]] == ["metric", "kb", "kb"]
    other = env.client.get("/api/incidents/INC-0002").json()
    assert other["kb_match"] is None and other["feedback"] == {"rating": None}


def test_detail_has_plans_actions_and_approvals(env: Env) -> None:
    body = env.client.get("/api/incidents/INC-0001").json()
    assert body["plans"] == [
        {
            "id": "PLAN-0001",
            "hypothesis_id": None,
            "steps": [
                {
                    "action_id": "restart_service",
                    "params": {"service": "inventory"},
                    "rationale": "clears the stuck pool",
                    "tier": "T1",
                }
            ],
            "risk_tier": "T1",
            "policy_decision": "approval",
            "policy_reasons": ["T1 action", "suggest mode"],
            "success_criteria": [
                {"signal": "p95_ms", "op": "<=", "value": "1.2x baseline", "window_s": 60}
            ],
            "simulation": {"action_id": "restart_service", "changes": [], "warnings": []},
            "created_at": "2026-12-05T10:15:50Z",
        }
    ]
    (action,) = body["actions"]
    assert (action["id"], action["plan_id"], action["state"], action["ticket_id"]) == (
        "ACT-0001",
        "PLAN-0001",
        "succeeded",
        "TKT-1",
    )
    (approval,) = body["approvals"]
    assert (approval["id"], approval["action_id"], approval["status"], approval["decided_by"]) == (
        "APR-0001",
        "ACT-0001",
        "approved",
        "admin",
    )
    other = env.client.get("/api/incidents/INC-0002").json()
    assert other["plans"] == other["actions"] == other["approvals"] == other["verifications"] == []


def test_detail_without_verification_store(env: Env) -> None:
    env.state.verifications = None
    body = env.client.get("/api/incidents/INC-0001").json()
    assert body["verifications"] == []
    assert body["kb_match"]["entry_id"] == "KB-0002"


# --- feedback ----------------------------------------------------------------------------------


def test_feedback_is_stored_shown_and_counted_in_the_kb(env: Env) -> None:
    resp = env.client.post(
        "/api/incidents/INC-0001/feedback", json={"rating": "up", "comment": " correct root cause "}
    )
    assert resp.status_code == 200
    stored = {
        "rating": "up",
        "comment": "correct root cause",
        "by": "admin",
        "at": "2026-12-05T10:25:30Z",
    }
    assert resp.json() == stored
    assert env.client.get("/api/incidents/INC-0001").json()["feedback"] == stored
    kb = {e["id"]: e["feedback"] for e in env.client.get("/api/kb").json()["items"]}
    assert kb == {"KB-0001": {"up": 1, "down": 0}, "KB-0002": {"up": 1, "down": 0}}

    # a second rating replaces the first (incident and KB)
    resp = env.client.post("/api/incidents/1/feedback", json={"rating": "down"})
    assert resp.json() == {**stored, "rating": "down", "comment": None}
    kb = {e["id"]: e["feedback"] for e in env.client.get("/api/kb").json()["items"]}
    assert kb["KB-0002"] == {"up": 0, "down": 1}


def test_feedback_without_kb_and_with_an_audit_sink(env: Env) -> None:
    env.state.kb = None
    audit = RecordingAudit([])
    env.state.audit = audit
    resp = env.client.post("/api/incidents/INC-0002/feedback", json={"rating": "down"})
    assert resp.status_code == 200 and resp.json()["rating"] == "down"
    assert audit.appended == [
        (
            "user:admin",
            "incident.feedback",
            {"incident_id": "INC-0002", "rating": "down", "comment": None},
            NOW,
        )
    ]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"rating": "meh"},
        {"rating": "UP"},
        {"rating": "up", "comment": "x" * 501},
        {"rating": "up", "comment": 5},
    ],
)
def test_feedback_validation(env: Env, body: dict[str, Any]) -> None:
    resp = env.client.post("/api/incidents/INC-0001/feedback", json=body)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"
    assert env.client.get("/api/incidents/INC-0001").json()["feedback"] == {"rating": None}


def test_feedback_comment_of_500_chars_is_accepted(env: Env) -> None:
    resp = env.client.post(
        "/api/incidents/INC-0001/feedback", json={"rating": "up", "comment": "x" * 500}
    )
    assert resp.status_code == 200 and len(resp.json()["comment"]) == 500


@pytest.mark.parametrize("raw", ["INC-0099", "AN-0001", "garbage"])
def test_feedback_unknown_incident_404(env: Env, raw: str) -> None:
    resp = env.client.post(f"/api/incidents/{raw}/feedback", json={"rating": "up"})
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "not_found"


def test_feedback_needs_operator(env: Env) -> None:
    _with_auth(env)
    body = {"rating": "up"}
    assert env.client.post("/api/incidents/1/feedback", json=body).status_code == 401
    resp = env.client.post("/api/incidents/1/feedback", json=body, headers=_headers(env, "viewer"))
    assert resp.status_code == 403 and resp.json()["error"]["code"] == "forbidden"
    resp = env.client.post(
        "/api/incidents/1/feedback", json=body, headers=_headers(env, "operator")
    )
    assert resp.status_code == 200 and resp.json()["by"] == "ops"


# --- report.md ---------------------------------------------------------------------------------


def test_report_markdown_download(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(incidents_module, "MAX_LIMIT", 2)  # exercise trace paging
    env.client.post("/api/incidents/1/feedback", json={"rating": "up"})
    resp = env.client.get("/api/incidents/1/report.md")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/markdown; charset=utf-8"
    assert resp.headers["content-disposition"] == 'attachment; filename="INC-0001.md"'
    text = resp.text
    assert text.startswith("# Incident report INC-0001: ")
    assert "Generated by Sentinel Scribe at 2026-12-05T10:25:30Z." in text
    for section in SECTIONS:
        assert f"\n## {section}\n" in text, section
    assert "PLAN-0001" in text and "ACT-0001" in text and "APR-0001 approved by admin" in text
    assert "### VER-0001 (action ACT-0001): success" in text
    assert "### VER-0002 (action ACT-0001): pending" in text
    assert "| **total** | 3 | 0 | 15 | 6 | 30 |" in text  # all three trace steps
    assert "Entry KB-0002, similarity 0.92." in text
    assert "| Operator feedback | up |" in text


def test_report_for_a_bare_incident(env: Env) -> None:
    resp = env.client.get("/api/incidents/INC-0002/report.md")
    assert resp.status_code == 200
    assert resp.headers["content-disposition"] == 'attachment; filename="INC-0002.md"'
    assert "_No actions were executed._" in resp.text
    assert "_No verification ran._" in resp.text


@pytest.mark.parametrize("raw", ["INC-0099", "KB-0001", "garbage"])
def test_report_unknown_incident_404(env: Env, raw: str) -> None:
    resp = env.client.get(f"/api/incidents/{raw}/report.md")
    assert resp.status_code == 404 and resp.json()["error"]["code"] == "not_found"


def test_report_503_without_repo(env: Env) -> None:
    env.state.repo = None
    resp = env.client.get("/api/incidents/INC-0001/report.md")
    assert resp.status_code == 503 and resp.json()["error"]["code"] == "dependency_unavailable"


# --- GET /api/kb -------------------------------------------------------------------------------


def test_kb_list_shape_and_paging(env: Env) -> None:
    body = env.client.get("/api/kb").json()
    assert body["total"] == 2
    newest = body["items"][0]
    assert newest == {
        "id": "KB-0002",
        "fingerprint": {
            "root_service": "inventory",
            "category": "dependency_failure",
            "signals": ["p95_ms"],
            "log_templates": [],
            "had_recent_deploy": False,
        },
        "category": "dependency_failure",
        "root_service": "inventory",
        "resolution_action_id": "restart_service",
        "success_count": 1,
        "failure_count": 0,
        "success_rate": 1.0,
        "last_incident_id": "INC-0001",
        "feedback": {"up": 0, "down": 0},
    }
    assert body["items"][1]["success_rate"] == 0.0
    page = env.client.get("/api/kb", params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 2 and [e["id"] for e in page["items"]] == ["KB-0001"]
    assert env.client.get("/api/kb", params={"offset": 5}).json() == {"items": [], "total": 2}


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 201}, {"offset": -1}])
def test_kb_list_rejects_bad_params(env: Env, params: dict[str, Any]) -> None:
    resp = env.client.get("/api/kb", params=params)
    assert resp.status_code == 422 and resp.json()["error"]["code"] == "validation_error"


def test_kb_list_accepts_limit_200(env: Env) -> None:
    assert env.client.get("/api/kb", params={"limit": 200}).status_code == 200


def test_kb_503_without_kb(env: Env) -> None:
    env.state.kb = None
    resp = env.client.get("/api/kb")
    assert resp.status_code == 503
    assert resp.json()["error"] == {
        "code": "dependency_unavailable",
        "message": "the knowledge base is not available",
        "details": {"component": "kb"},
    }


def test_kb_needs_a_viewer_token_when_auth_is_on(env: Env) -> None:
    _with_auth(env)
    assert env.client.get("/api/kb").status_code == 401
    assert env.client.get("/api/kb", headers=_headers(env, "viewer")).status_code == 200


# --- websocket ---------------------------------------------------------------------------------


def test_ws_forwards_verification_update(env: Env) -> None:
    row = env.portal.call(env.verifications.get_verification, 2)
    assert row is not None
    data = verification_out(row, PROGRESS)
    with env.client.websocket_connect("/ws") as ws:
        ws.portal.call(env.bus.publish, "verification.update", data)
        msg = ws.receive_json()
    assert msg == {"type": "verification.update", "ts": "2026-12-05T10:05:00Z", "data": data}
    assert msg["data"]["outcome"] == "pending" and msg["data"]["elapsed_s"] == 12
