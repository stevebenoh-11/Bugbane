"""GET /api/anomalies, /api/incidents, /api/incidents/{id} with a real repo on SQLite; the services
/graph wiring of AppState; and WebSocket forwarding of anomaly/incident events.

Everything that touches the async engine runs on the TestClient's event loop (`client.portal`), so
pooled aiosqlite connections never cross loops.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from anyio.from_thread import BlockingPortal
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel_brain.api.anomalies import router as anomalies_router
from sentinel_brain.api.incidents import router as incidents_router
from sentinel_brain.api.state import AppState
from sentinel_brain.bus import EventBus
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.correlation.graph import BlastRadius
from sentinel_brain.db.incident_repo import IncidentRepo
from sentinel_brain.db.migrate import upgrade_to_head
from sentinel_brain.db.session import create_engine, make_sessionmaker
from sentinel_brain.investigation.model import (
    Diagnosis,
    EvidenceDraft,
    ScoredHypothesis,
    TraceStep,
    VerifiedClaim,
)
from sentinel_brain.investigation.trace import RepoTraceSink
from sentinel_brain.tests.brain_api_support import T0 as TELEMETRY_T0
from sentinel_brain.tests.brain_api_support import make_app, make_state, record
from sentinel_brain.tests.incidents_support import assessment, at, candidate, sqlite_url

BUS_TS = TELEMETRY_T0 + timedelta(minutes=5)


@dataclass
class Env:
    client: TestClient
    repo: IncidentRepo
    state: AppState
    bus: EventBus

    @property
    def portal(self) -> BlockingPortal:
        portal = self.client.portal
        assert portal is not None, "use the TestClient as a context manager"
        return portal


def _app(state: AppState) -> FastAPI:
    app = make_app(state)
    app.include_router(anomalies_router)
    app.include_router(incidents_router)
    return app


async def _seed(repo: IncidentRepo) -> None:
    """AN-1 inventory, AN-2 orders, AN-3 gateway -> INC-1 (p82, OPEN); AN-4 payments (closed)
    -> INC-2 (p40, RESOLVED); AN-5 orders unlinked, open."""
    a1 = await repo.open_anomaly(candidate("inventory", "p95_ms", explanation="inv slow"), at(0))
    a2 = await repo.open_anomaly(candidate("orders", "p95_ms"), at(5))
    a3 = await repo.open_anomaly(candidate("gateway", "error_rate"), at(10))
    await repo.create_incident(assessment(), [a1.id, a2.id, a3.id], at(12), mttd_s=12.0)
    a4 = await repo.open_anomaly(candidate("payments", "error_rate", severity="warning"), at(20))
    inc2 = await repo.create_incident(
        assessment(root="payments", affected=("payments",), priority=40.0, severity="warning"),
        [a4.id],
        at(21),
        mttd_s=1.0,
    )
    await repo.close_anomaly(a4.id, at(50))
    await repo.transition(inc2.id, "RESOLVED", at(60), "symptoms cleared without action")
    await repo.open_anomaly(candidate("orders", "mem_mb", severity="info"), at(30))


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    url = sqlite_url(tmp_path)
    upgrade_to_head(url)  # sync test fixture: no running loop here
    engine: AsyncEngine = create_engine(url)
    repo = IncidentRepo(make_sessionmaker(engine))
    bus = EventBus(clock=lambda: BUS_TS)
    state = make_state(bus=bus)
    state.repo = repo
    with TestClient(_app(state)) as client:
        env = Env(client=client, repo=repo, state=state, bus=bus)
        env.portal.call(_seed, repo)
        try:
            yield env
        finally:
            env.portal.call(engine.dispose)


def _assert_error(body: dict[str, Any], code: str) -> None:
    assert set(body) == {"error"}
    assert body["error"]["code"] == code
    assert isinstance(body["error"]["message"], str)
    assert isinstance(body["error"]["details"], dict)


# --- anomalies -------------------------------------------------------------------------------


def test_list_anomalies_all_and_filters(env: Env) -> None:
    body = env.client.get("/api/anomalies").json()
    assert body["total"] == 5
    assert [a["id"] for a in body["items"]] == [
        "AN-0005",
        "AN-0004",
        "AN-0003",
        "AN-0002",
        "AN-0001",
    ]
    by_id = {a["id"]: a for a in body["items"]}
    assert by_id["AN-0001"]["incident_id"] == "INC-0001"
    assert by_id["AN-0001"]["explanation"] == "inv slow"
    assert by_id["AN-0004"]["incident_id"] == "INC-0002"
    assert by_id["AN-0005"]["incident_id"] is None

    body = env.client.get("/api/anomalies", params={"open": "true", "service": "orders"}).json()
    assert (body["total"], [a["id"] for a in body["items"]]) == (2, ["AN-0005", "AN-0002"])

    body = env.client.get("/api/anomalies", params={"open": "false"}).json()
    assert (body["total"], [a["id"] for a in body["items"]]) == (1, ["AN-0004"])

    body = env.client.get("/api/anomalies", params={"limit": 2, "offset": 1}).json()
    assert (body["total"], [a["id"] for a in body["items"]]) == (5, ["AN-0004", "AN-0003"])


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 501}, {"offset": -1}, {"open": "maybe"}]
)
def test_list_anomalies_rejects_bad_params(env: Env, params: dict[str, Any]) -> None:
    resp = env.client.get("/api/anomalies", params=params)
    assert resp.status_code == 422
    _assert_error(resp.json(), "validation_error")


# --- incidents -------------------------------------------------------------------------------


def test_list_incidents_sort_and_state_filters(env: Env) -> None:
    body = env.client.get("/api/incidents").json()
    assert body["total"] == 2
    assert [i["id"] for i in body["items"]] == ["INC-0001", "INC-0002"]  # priority desc
    assert body["items"][1]["state"] == "RESOLVED"
    assert body["items"][1]["mttr_s"] == 39.0

    body = env.client.get("/api/incidents", params={"sort": "opened_at"}).json()
    assert [i["id"] for i in body["items"]] == ["INC-0002", "INC-0001"]

    body = env.client.get("/api/incidents", params={"state": "OPEN,INVESTIGATING"}).json()
    assert (body["total"], [i["id"] for i in body["items"]]) == (1, ["INC-0001"])

    resp = env.client.get("/api/incidents?state=OPEN&state=resolved&limit=1&offset=1")
    body = resp.json()
    assert (body["total"], [i["id"] for i in body["items"]]) == (2, ["INC-0002"])


@pytest.mark.parametrize(
    ("query", "status", "code"),
    [
        ("state=OPEN,NOPE", 400, "bad_request"),
        ("sort=severity", 400, "bad_request"),
        ("limit=501", 422, "validation_error"),
    ],
)
def test_list_incidents_bad_params(env: Env, query: str, status: int, code: str) -> None:
    resp = env.client.get(f"/api/incidents?{query}")
    assert resp.status_code == status
    _assert_error(resp.json(), code)


def test_unknown_state_lists_allowed_values(env: Env) -> None:
    body = env.client.get("/api/incidents?state=NOPE").json()
    assert body["error"]["details"]["unknown"] == ["NOPE"]
    assert "AWAITING_APPROVAL" in body["error"]["details"]["allowed"]


@pytest.mark.parametrize("raw", ["INC-0001", "inc-1", "1"])
def test_incident_detail_shape(env: Env, raw: str) -> None:
    resp = env.client.get(f"/api/incidents/{raw}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == "INC-0001"
    assert body["state"] == "OPEN"
    assert [t["kind"] for t in body["timeline"]] == ["detected"] * 3 + ["correlated"]
    assert body["timeline"][0] == {
        "ts": "2026-12-05T10:15:30Z",
        "kind": "detected",
        "message": "inv slow",
        "ref": "AN-0001",
    }
    assert body["root_candidates"][0]["service"] == "inventory"
    assert [a["id"] for a in body["anomalies"]] == ["AN-0001", "AN-0002", "AN-0003"]
    assert body["anomalies"][0]["baseline"] == {"mean": 80.0, "std": 3.0}
    assert body["evidence"] == [] and body["plans"] == [] and body["verifications"] == []
    assert body["rca_status"] is None
    assert body["kb_match"] is None
    assert body["feedback"] == {"rating": None}
    assert body["confidence"] is None
    assert body["llm_cost_usd"] == 0.0


@pytest.mark.parametrize("raw", ["INC-0099", "AN-0001", "garbage", "0"])
def test_incident_detail_not_found(env: Env, raw: str) -> None:
    resp = env.client.get(f"/api/incidents/{raw}")
    assert resp.status_code == 404
    _assert_error(resp.json(), "not_found")


@pytest.mark.parametrize(
    "path",
    ["/api/anomalies", "/api/incidents", "/api/incidents/INC-0001", "/api/incidents/1/trace"],
)
def test_endpoints_503_without_repo(path: str) -> None:
    state = make_state()
    assert state.repo is None
    with TestClient(_app(state)) as client:
        resp = client.get(path)
    assert resp.status_code == 503
    _assert_error(resp.json(), "dependency_unavailable")


# --- services / graph wiring -----------------------------------------------------------------


def test_services_and_graph_use_state_fields() -> None:
    store = TelemetryStore()
    record(store, TELEMETRY_T0)
    state = make_state(store)
    state.open_incident_by_service = {"orders": "INC-0004"}
    state.blast_radius = BlastRadius(incident_id="INC-0004", root="orders", affected=["gateway"])
    with TestClient(_app(state)) as client:
        services = client.get("/api/services").json()["items"]
        graph = client.get("/api/graph").json()
    by_name = {s["name"]: s["open_incident_id"] for s in services}
    assert by_name["orders"] == "INC-0004"
    assert by_name["gateway"] is None
    assert graph["blast_radius"] == {
        "incident_id": "INC-0004",
        "root": "orders",
        "affected": ["gateway"],
    }


# --- websocket -------------------------------------------------------------------------------


def test_ws_forwards_incident_and_anomaly_events(env: Env) -> None:
    summary = env.portal.call(env.repo.incident_summary, 1).model_dump(mode="json")
    anomaly = env.portal.call(env.repo.anomaly_out, 5).model_dump(mode="json")
    with env.client.websocket_connect("/ws") as ws:
        ws.portal.call(env.bus.publish, "incident.created", summary)
        msg = ws.receive_json()
        assert msg == {"type": "incident.created", "ts": "2026-12-05T10:05:00Z", "data": summary}

        ws.portal.call(env.bus.publish, "anomaly.new", anomaly)
        assert ws.receive_json() == {
            "type": "anomaly.new",
            "ts": "2026-12-05T10:05:00Z",
            "data": anomaly,
        }

        ws.portal.call(env.bus.publish, "incident.updated", {"bad": object()})  # dropped, logged
        ws.portal.call(env.bus.publish, "docker.event", {"action": "die"})  # never forwarded
        ws.portal.call(env.bus.publish, "incident.updated", summary)
        assert ws.receive_json()["type"] == "incident.updated"

        ws.portal.call(env.bus.publish, "telemetry.tick", {})
        assert ws.receive_json()["type"] == "metrics.tick"
    assert env.bus.subscriber_count == 0


# --- Phase 4: evidence, hypotheses, agent trace ----------------------------------------------


async def _seed_rca(repo: IncidentRepo, bus: EventBus) -> None:
    await repo.add_evidence(
        1,
        [
            EvidenceDraft("metric", "prometheus:p95_ms{service=inventory}", "inventory p95 900 ms",
                          {"values": {"p95_ms": 900.0}}),
            EvidenceDraft("event", "docker:events", "inventory restarted", {"action": "restart"}),
        ],
        captured_at=at(15),
    )  # fmt: skip
    claim = VerifiedClaim("inventory p95 900 ms", "EV-0001", "inventory", 900.0, True)
    hyp = ScoredHypothesis(
        rank=1,
        root_service="inventory",
        category="dependency_failure",
        explanation="inventory is slow.",
        evidence_ids=("EV-0001", "EV-0002"),
        claims=(claim,),
        llm_confidence=0.8,
        grounding_score=1.0,
        heuristic_agreement=1.0,
        kb_match=None,
        final_confidence=0.88,
        status="accepted",
    )
    await repo.save_diagnosis(
        1,
        Diagnosis(
            rca_status="CONCLUSIVE",
            summary="inventory is slow",
            hypotheses=(hyp,),
            missing_information=(),
            degraded_mode=False,
        ),
    )
    sink = RepoTraceSink(repo, bus, clock=lambda: at(16))
    await sink.emit(1, TraceStep("investigator", "precollect", "3 services", "2 items"))
    await sink.emit(
        1, TraceStep("diagnoser", "llm:rca", "2 evidence items", "ok", 812.0, "m", 9, 3)
    )


def test_incident_detail_has_evidence_and_hypotheses(env: Env) -> None:
    env.portal.call(_seed_rca, env.repo, env.bus)
    body = env.client.get("/api/incidents/INC-0001").json()
    assert [e["id"] for e in body["evidence"]] == ["EV-0001", "EV-0002"]
    assert body["evidence"][0]["captured_at"] == "2026-12-05T10:15:45Z"
    hyp = body["hypotheses"][0]
    assert (hyp["id"], hyp["status"], hyp["evidence_ids"]) == (
        "HYP-0001",
        "accepted",
        ["EV-0001", "EV-0002"],
    )
    assert hyp["claims"][0]["verified"] is True and hyp["claims"][0]["reason"] is None
    assert body["rca_status"] == "CONCLUSIVE"
    assert body["missing_information"] == []
    assert (body["root_service"], body["confidence"]) == ("inventory", 0.88)


def test_incident_trace_endpoint(env: Env) -> None:
    env.portal.call(_seed_rca, env.repo, env.bus)
    body = env.client.get("/api/incidents/INC-0001/trace").json()
    assert body["total"] == 2
    assert body["items"][1] == {
        "seq": 2,
        "ts": "2026-12-05T10:15:46Z",
        "agent": "diagnoser",
        "step": "llm:rca",
        "input_summary": "2 evidence items",
        "output_summary": "ok",
        "duration_ms": 812.0,
        "model": "m",
        "tokens_in": 9,
        "tokens_out": 3,
        "ok": True,
    }
    page = env.client.get("/api/incidents/1/trace?limit=1&offset=1").json()
    assert (page["total"], [i["seq"] for i in page["items"]]) == (2, [2])
    assert env.client.get("/api/incidents/INC-0002/trace").json() == {"items": [], "total": 0}


@pytest.mark.parametrize(
    ("path", "status", "code"),
    [
        ("/api/incidents/INC-0099/trace", 404, "not_found"),
        ("/api/incidents/AN-0001/trace", 404, "not_found"),
        ("/api/incidents/1/trace?limit=0", 422, "validation_error"),
        ("/api/incidents/1/trace?offset=-1", 422, "validation_error"),
    ],
)
def test_incident_trace_errors(env: Env, path: str, status: int, code: str) -> None:
    resp = env.client.get(path)
    assert resp.status_code == status
    _assert_error(resp.json(), code)


def _wait_for_subscriber(bus: EventBus) -> None:
    """The endpoint subscribes just after `accept`; don't publish before that."""
    deadline = time.monotonic() + 5.0
    while bus.subscriber_count == 0 and time.monotonic() < deadline:
        time.sleep(0.005)
    assert bus.subscriber_count > 0


def test_ws_forwards_agent_trace(env: Env) -> None:
    sink = RepoTraceSink(env.repo, env.bus, clock=lambda: at(16))
    with env.client.websocket_connect("/ws") as ws:
        _wait_for_subscriber(env.bus)
        ws.portal.call(sink.emit, 1, TraceStep("grounding", "grounding", "H1", "2/2 claims"))
        msg = ws.receive_json()
    assert msg["type"] == "agent.trace"
    assert msg["data"]["incident_id"] == "INC-0001"
    assert msg["data"]["seq"] == 1
    assert msg["data"]["output_summary"] == "2/2 claims"
