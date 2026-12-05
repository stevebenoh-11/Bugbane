"""Phase 9 item 1: predictive OOM alert + pre-emptive restart (D-004, D-065).

Unit level: the assessment keeps a predicted exhaustion as the diagnosis when the container stops
after the prediction (the pre-emptive restart), the title carries the ETA, `exhausts_at` is an
absolute deadline, the detail's `prediction` block, the planner's pre-emptive wording.
End to end (no Docker): synthetic S1 leak -> Monitor -> Investigation (fallback) -> Remediation
with a fake executor that restarts orders -> the restart happens before the limit, the incident
stays `resource_exhaustion`, and the prediction reads "averted".
"""

from __future__ import annotations

import itertools
import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sentinel_brain.agents.investigation import InvestigationAgent
from sentinel_brain.agents.monitor import MonitorAgent
from sentinel_brain.agents.remediation import RemediationAgent, candidates
from sentinel_brain.api.prediction import prediction_out, preemptive_reason
from sentinel_brain.api.remediation_common import action_out, approval_out
from sentinel_brain.api.state import AppState
from sentinel_brain.audit.log import HashChainAuditLog
from sentinel_brain.bus import EventBus
from sentinel_brain.catalog import load_catalog
from sentinel_brain.collectors.model import (
    ContainerSample,
    DockerEvent,
    DockerPoll,
    EdgeSample,
    PromPoll,
    PromServiceSample,
)
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.correlation.assess import assess
from sentinel_brain.correlation.callgraph import CallGraph
from sentinel_brain.correlation.changes import ChangeTracker
from sentinel_brain.correlation.model import AnomalyRef, ChangeEvent
from sentinel_brain.db.incident_repo import AnomalyOut
from sentinel_brain.db.remediation_repo import RemediationRepo
from sentinel_brain.detection.config import PredictiveConfig, load_detection_config
from sentinel_brain.detection.engine import DetectionEngine
from sentinel_brain.detection.model import AnomalyKind, DetectorName, Severity
from sentinel_brain.detection.predictive import predict_memory
from sentinel_brain.investigation.trace import RepoTraceSink
from sentinel_brain.llm.factory import build_gateway
from sentinel_brain.policy.config import load_policy_config
from sentinel_brain.policy.engine import RulePolicyEngine
from sentinel_brain.policy.model import ExecResult, Simulation, Ticket
from sentinel_brain.settings import (
    DEFAULT_DETECTION_PATH,
    DEFAULT_POLICY_PATH,
    DEFAULT_SERVICES_PATH,
    BrainSettings,
)
from sentinel_brain.tests.detection_support import at as det_at
from sentinel_brain.tests.detection_support import snapshot
from sentinel_brain.tests.incidents_support import T0, candidate, migrated_repo

CATALOG = load_catalog(DEFAULT_SERVICES_PATH)
GRAPH = CallGraph.from_catalog(CATALOG)
_IDS = itertools.count(1)
LIMIT_MB = 256.0


def _at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _ref(
    service: str,
    signal: str,
    *,
    start: float = 0.0,
    detector: DetectorName = "ewma",
    severity: Severity = "warning",
    kind: AnomalyKind = "observed",
    eta_s: float | None = None,
    ended: float | None = None,
) -> AnomalyRef:
    return AnomalyRef(
        id=next(_IDS),
        service=service,
        signal=signal,
        detector=detector,
        kind=kind,
        severity=severity,
        score=0.8,
        started_at=_at(start),
        ended_at=_at(ended) if ended is not None else None,
        eta_s=eta_s,
    )


def _predicted(start: float = 0.0, eta_s: float | None = 220.0, **kw: Any) -> AnomalyRef:
    return _ref(
        "orders", "mem_mb", detector="predictive", kind="predicted", start=start, eta_s=eta_s, **kw
    )


# --- assessment ------------------------------------------------------------------


def test_predicted_title_carries_the_eta() -> None:
    result = assess([_predicted(eta_s=220.0)], GRAPH, CATALOG, [], now=_at(5))
    assert result.category == "resource_exhaustion"
    assert result.title == "orders memory exhaustion predicted in ~3m40s"


def test_soonest_open_eta_wins_over_a_closed_one() -> None:
    anomalies = [_predicted(eta_s=100.0, ended=20.0), _predicted(start=30, eta_s=250.0)]
    result = assess(anomalies, GRAPH, CATALOG, [], now=_at(40))
    assert result.title == "orders memory exhaustion predicted in ~4m10s"


def test_preemptive_restart_after_the_prediction_is_not_a_crash() -> None:
    """Live S1 regression: Sentinel's own restart (kill + die exit 0) turned the incident into
    'orders crashed (exit 0)'. The prediction came first, so it stays resource exhaustion."""
    anomalies = [
        _predicted(eta_s=230.0),
        _ref("orders", "container", detector="event", severity="info", start=25),
        _ref("gateway", "error_rate", start=30),
    ]
    changes = [ChangeEvent(_at(25), "orders", "die", "exit 0")]
    result = assess(anomalies, GRAPH, CATALOG, changes, now=_at(40))
    assert result.root_service == "orders"
    assert result.category == "resource_exhaustion"
    assert result.title == "orders memory exhaustion predicted in ~3m50s"


def test_oom_after_the_prediction_is_resource_exhaustion() -> None:
    anomalies = [
        _predicted(eta_s=10.0),
        _ref("orders", "container", detector="event", severity="critical", start=12),
    ]
    changes = [ChangeEvent(_at(12), "orders", "oom", "out of memory")]
    result = assess(anomalies, GRAPH, CATALOG, changes, now=_at(20))
    assert result.category == "resource_exhaustion"
    assert result.title == "orders memory exhausted (OOM-killed after a predicted exhaustion)"


def test_crash_before_the_prediction_keeps_the_crash_rule() -> None:
    anomalies = [
        _ref("orders", "container", detector="event", severity="critical", start=0),
        _predicted(start=60),
    ]
    changes = [ChangeEvent(_at(0), "orders", "die", "exit 1")]
    result = assess(anomalies, GRAPH, CATALOG, changes, now=_at(70))
    assert result.category == "crash"
    assert result.title == "orders crashed (exit 1)"


# --- detector + read model ------------------------------------------------------------------


def test_predictive_candidate_records_when_its_eta_was_computed() -> None:
    cfg = PredictiveConfig()
    snaps = [
        snapshot(det_at(i), mem_mb=150 + 2.5 * i, mem_pct=(150 + 2.5 * i) * 100 / LIMIT_MB)
        for i in range(14)
    ]
    found = predict_memory(det_at(13), "orders", snaps, cfg)
    assert found is not None
    assert found.candidate.details["computed_at"] == det_at(13).isoformat()


async def test_exhausts_at_is_computed_at_plus_eta(tmp_path: Path) -> None:
    async with migrated_repo(tmp_path) as repo:
        c = candidate(
            "orders",
            "mem_mb",
            detector="predictive",
            kind="predicted",
            severity="warning",
            eta_s=220.4,
            threshold=LIMIT_MB,
            details={"computed_at": _at(30).isoformat()},
        )
        ref = await repo.open_anomaly(c, _at(0))
        assert ref.eta_s == pytest.approx(220.4)
        legacy = await repo.open_anomaly(
            candidate("orders", "mem_mb", detector="predictive", kind="predicted", eta_s=100.0),
            _at(10),
        )
        observed = await repo.open_anomaly(candidate("orders", "p95_ms", eta_s=50.0), _at(10))
        items, _ = await repo.list_anomalies(open_only=None, service=None, limit=10, offset=0)
        by_id = {int(a.id.split("-")[1]): a for a in items}
        # 30 s (computed) + 220.4 s -> 250.4 s after T0, second precision
        assert by_id[ref.id].exhausts_at == "2026-12-05T10:19:40Z"
        assert by_id[legacy.id].exhausts_at == "2026-12-05T10:17:20Z"  # start + eta
        assert by_id[observed.id].exhausts_at is None


# --- prediction block + planner wording ----------------------------------------------------------


def _anomaly_out(
    *,
    id_: str = "AN-0007",
    service: str = "orders",
    kind: str = "predicted",
    detector: str = "predictive",
    started: float = 0.0,
    ended: float | None = None,
    exhausts: float | None = 240.0,
    explanation: str = "orders memory rising 0.50 MB/s (R²=1.00); limit 256 MB reached in ~4m00s.",
) -> AnomalyOut:
    def iso(seconds: float) -> str:
        return _at(seconds).strftime("%Y-%m-%dT%H:%M:%SZ")

    return AnomalyOut(
        id=id_,
        service=service,
        signal="mem_mb" if kind == "predicted" else "container",
        detector=detector,
        kind=kind,
        value=150.0,
        baseline=None,
        threshold=LIMIT_MB if kind == "predicted" else None,
        score=0.5,
        severity="warning",
        eta_s=240.0 if kind == "predicted" else None,
        explanation=explanation,
        started_at=iso(started),
        ended_at=iso(ended) if ended is not None else None,
        incident_id="INC-0001",
        exhausts_at=iso(exhausts) if exhausts is not None else None,
    )


def _action(
    state: str = "succeeded", finished: float = 30.0, action_id: str = "restart_service"
) -> dict[str, Any]:
    return {
        "id": "ACT-0003",
        "action_id": action_id,
        "params": {"service": "orders"},
        "state": state,
        "started_at": _at(finished - 3).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "finished_at": _at(finished).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def test_prediction_active_counts_down() -> None:
    out = prediction_out([_anomaly_out()], [], "DIAGNOSED", _at(40), "orders")
    assert out is not None
    assert out["status"] == "active"
    assert out["remaining_s"] == 200.0
    assert out["exhausts_at"] == "2026-12-05T10:19:30Z"
    assert (out["service"], out["resource"], out["limit"]) == ("orders", "memory", LIMIT_MB)
    assert out["preempted_by"] is None


def test_prediction_averted_by_a_restart_before_the_deadline() -> None:
    out = prediction_out([_anomaly_out(ended=60)], [_action()], "VERIFYING", _at(70), "orders")
    assert out is not None
    assert out["status"] == "averted"
    assert (out["preempted_by"], out["preempted_action"]) == ("ACT-0003", "restart_service")
    assert out["margin_s"] == 210.0  # deadline 240 s - restart finished at 30 s
    assert out["remaining_s"] is None


def test_prediction_not_averted_by_failed_late_or_unrelated_actions() -> None:
    anomalies = [_anomaly_out(ended=60)]
    for action in (
        _action(state="failed"),
        _action(finished=300.0),
        _action(action_id="notify_oncall"),
    ):
        out = prediction_out(anomalies, [action], "RESOLVED", _at(400), "orders")
        assert out is not None and out["status"] == "cleared"


def test_prediction_exhausted_after_an_oom_kill() -> None:
    oom = _anomaly_out(
        id_="AN-0009",
        kind="observed",
        detector="event",
        started=245,
        exhausts=None,
        explanation="orders container sentinel-orders-1 was OOM-killed.",
    )
    out = prediction_out([_anomaly_out(ended=250), oom], [], "OPEN", _at(260), "orders")
    assert out is not None and out["status"] == "exhausted"


def test_no_prediction_without_a_predicted_anomaly() -> None:
    observed = _anomaly_out(kind="observed", detector="ewma", exhausts=None)
    assert prediction_out([observed], [], "OPEN", _at(10), "orders") is None


def test_preemptive_reason_rewords_the_restart_only_before_the_limit() -> None:
    cands = candidates("resource_exhaustion", "orders", None)
    out = preemptive_reason(cands, [_anomaly_out()], "orders", _at(20))
    assert out[0][0] == "restart_service"
    assert out[0][2] == (
        "pre-emptive restart: orders memory limit predicted in ~3m40s (AN-0007); "
        "restarting now frees it before the limit is hit"
    )
    assert out[1] == cands[1]  # increase_memory_limit untouched
    assert preemptive_reason(cands, [_anomaly_out()], "orders", _at(241)) == cands
    assert preemptive_reason(cands, [_anomaly_out(ended=10)], "orders", _at(20)) == cands
    assert preemptive_reason(cands, [_anomaly_out()], "payments", _at(20)) == cands


# --- end to end: S1 ------------------------------------------------------------------

APPS = ("gateway", "orders", "payments", "inventory")
BASE_P95 = {"gateway": 40.0, "orders": 30.0, "payments": 5.0, "inventory": 5.0}
EDGES = (
    EdgeSample("gateway", "orders", "http", 16.0, 0.0),
    EdgeSample("gateway", "inventory", "http", 4.0, 0.0),
    EdgeSample("orders", "payments", "http", 16.0, 0.0),
    EdgeSample("orders", "inventory", "http", 16.0, 0.0),
)
LEAK_MB_PER_TICK = 2.5  # 0.5 MB/s (D-004)


class LeakWorld:
    """Synthetic 5 s ticks; orders leaks memory once `leak()` is called until `restart()`."""

    def __init__(self) -> None:
        self.rng = random.Random(11)  # noqa: S311 - simulated telemetry noise
        self.store = TelemetryStore(step_s=5)
        self.t = 0
        self.orders_mem = 60.0
        self.leaking = False
        self.restarts = 0

    @property
    def now(self) -> datetime:
        return T0 + timedelta(seconds=5 * (self.t - 1))

    def leak(self) -> None:
        self.leaking = True

    def restart(self) -> None:
        """What the executor's restart_service does to orders: kill, orderly die, start."""
        ts = self.now + timedelta(seconds=1)
        for action, code in (("kill", None), ("die", 0), ("start", None)):
            self.store.record_event(
                DockerEvent(
                    ts=ts,
                    service="orders",
                    container="sentinel-orders-1",
                    action=action,
                    exit_code=code,
                    attributes={"sentinel.version": "v1"},
                )
            )
        self.leaking = False
        self.orders_mem = 60.0
        self.restarts += 1

    def tick(self) -> None:
        ts = T0 + timedelta(seconds=5 * self.t)
        self.t += 1
        if self.leaking:
            self.orders_mem += LEAK_MB_PER_TICK
        services = {
            s: PromServiceSample(
                s,
                rps=20.0 * self.rng.uniform(0.9, 1.1),
                p95_ms=BASE_P95[s] * self.rng.uniform(0.9, 1.1),
                error_rate=0.0,
                db_pool_in_use=0.0,
            )
            for s in APPS
        }
        containers = []
        for s in APPS:
            mem = self.orders_mem if s == "orders" else 60.0 + self.rng.uniform(-1, 1)
            containers.append(
                ContainerSample(
                    service=s,
                    container=f"sentinel-{s}-1",
                    container_id=f"id-{s}",
                    version="v1",
                    running=True,
                    health="healthy",
                    restarts=0,
                    cpu_pct=8.0 * self.rng.uniform(0.8, 1.2),
                    mem_mb=mem,
                    mem_pct=mem * 100.0 / LIMIT_MB,
                )
            )
        self.store.record_prom(PromPoll(ts=ts, services=services, edges=EDGES))
        self.store.record_docker(DockerPoll(ts=ts, containers=tuple(containers)))
        self.store.merge(ts, expected=APPS)


class RestartingExecutor:
    """Fake executor: a restart_service ticket restarts orders in the world (mem at that moment
    is remembered, so the test can prove the restart came before the limit)."""

    def __init__(self, world: LeakWorld) -> None:
        self.world = world
        self.executed: list[tuple[str, dict[str, Any], float]] = []

    async def execute(self, ticket: Ticket) -> ExecResult:
        self.executed.append((ticket.action_id, dict(ticket.params), self.world.orders_mem))
        if ticket.action_id == "restart_service":
            self.world.restart()
        return ExecResult(
            ticket.ticket_id,
            ticket.idempotency_key,
            "succeeded",
            {"containers": ["sentinel-orders-1"]},
        )

    async def simulate(self, ticket: Ticket) -> Simulation:
        return Simulation(ticket.action_id, (), ())

    async def health(self) -> str:
        return "ok"

    async def aclose(self) -> None:
        return None


async def test_s1_predicted_alert_and_preemptive_restart_before_the_limit(tmp_path: Path) -> None:
    world = LeakWorld()
    bus = EventBus(clock=lambda: world.now)
    settings = BrainSettings.from_env({"LLM_PROVIDER": "none"})
    async with migrated_repo(tmp_path) as repo:
        tracker = ChangeTracker()
        trace = RepoTraceSink(repo, bus)
        investigation = InvestigationAgent(
            gateway=build_gateway(settings),
            repo=repo,
            catalog=CATALOG,
            store=world.store,
            bus=bus,
            tracker=tracker,
            trace=trace,
            clock=lambda: world.now,
            settle_s=0.0,
        )
        executor = RestartingExecutor(world)
        remediation = RemediationAgent(
            repo=repo,
            store=RemediationRepo(repo._sm),
            engine=RulePolicyEngine(load_policy_config(DEFAULT_POLICY_PATH)),
            executor=executor,
            audit=HashChainAuditLog(repo._sm, clock=lambda: world.now),
            bus=bus,
            catalog=CATALOG,
            telemetry=world.store,
            tracker=tracker,
            trace=trace,
            approval_json=lambda r: approval_out(r).model_dump(mode="json"),
            action_json=lambda r: action_out(r).model_dump(mode="json"),
            clock=lambda: world.now,
        )
        state = AppState(settings=settings, catalog=CATALOG, store=world.store, bus=bus)
        monitor = MonitorAgent(
            engine=DetectionEngine(load_detection_config(DEFAULT_DETECTION_PATH), CATALOG),
            repo=repo,
            catalog=CATALOG,
            store=world.store,
            bus=bus,
            state=state,
            tracker=tracker,
        )

        async def step(n: int) -> None:
            for _ in range(n):
                world.tick()
                await monitor.on_tick(world.now)

        try:
            await step(48)  # 4 min warm-up: quiet
            world.leak()
            leak_start = world.now
            total = 0
            for _ in range(40):
                await step(1)
                _, total = await repo.list_incidents(
                    states=None, sort="opened_at", limit=5, offset=0
                )
                if total:
                    break
            assert total == 1
            incidents, _ = await repo.list_incidents(
                states=None, sort="opened_at", limit=5, offset=0
            )
            inc = int(incidents[0].id.split("-")[1])
            detail = await repo.incident_detail(inc)
            # Opened by the prediction, ~95 s into the leak, long before the 256 MB limit.
            assert [a.detector for a in detail.anomalies] == ["predictive"]
            assert detail.title.startswith("orders memory exhaustion predicted in ~")
            assert detail.category == "resource_exhaustion"
            assert (world.now - leak_start).total_seconds() <= 120
            assert "reached in ~" in detail.timeline[0].message
            first = detail.anomalies[0]
            assert first.exhausts_at is not None and first.eta_s is not None
            assert 200 <= first.eta_s < 300

            await investigation.investigate(inc)
            await remediation.plan(inc)
            assert [(a, p.get("service")) for a, p, _ in executor.executed] == [
                ("restart_service", "orders")
            ]
            assert executor.executed[0][2] < LIMIT_MB * 0.75  # restarted well before the limit
            detail = await repo.incident_detail(inc)
            planned = [e.message for e in detail.timeline if e.kind == "planned"]
            assert (
                planned
                and "pre-emptive restart: orders memory limit predicted in ~" in (planned[0])
            )

            await step(12)  # restart events reach the Monitor; the prediction closes
            detail = await repo.incident_detail(inc)
            assert detail.category == "resource_exhaustion"
            assert "crashed" not in detail.title
            assert detail.title.startswith("orders memory exhaustion predicted in ~")
            _, actions, _ = await repo.remediation_rows(inc)
            prediction = prediction_out(
                detail.anomalies,
                [action_out(a).model_dump(mode="json") for a in actions],
                detail.state,
                world.now,
                detail.root_service,
            )
            assert prediction is not None
            assert prediction["status"] == "averted"
            assert prediction["preempted_action"] == "restart_service"
            assert prediction["margin_s"] > 120
        finally:
            await investigation.stop()
            await remediation.stop()
