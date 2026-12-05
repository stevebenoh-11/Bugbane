"""Phase 6 Verifier: baselines, per-action criteria (D-006) and outcomes on a synthetic store that
the fake `sleep` advances one 5 s tick at a time (no Docker, no real waiting)."""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from sentinel_brain.catalog import Catalog, load_catalog
from sentinel_brain.collectors.model import (
    ContainerHealth,
    ContainerSample,
    DockerPoll,
    PromPoll,
    PromServiceSample,
)
from sentinel_brain.collectors.store import TelemetryStore
from sentinel_brain.settings import DEFAULT_SERVICES_PATH
from sentinel_brain.verification.criteria import (
    MEM_SLOPE_STEEP_MB_S,
    build_criteria,
    criteria_json,
    needs_verification,
)
from sentinel_brain.verification.model import PreAction, VerificationResult, Verifier
from sentinel_brain.verification.verifier import StoreVerifier, pre_action_json, slope_per_s

T0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)
STEP_S = 5
APPS = ("gateway", "orders", "payments", "inventory")
BASE_P95 = {"gateway": 120.0, "orders": 80.0, "payments": 60.0, "inventory": 40.0}


@dataclass
class Svc:
    p95: float
    err: float = 0.0
    health: ContainerHealth = "healthy"
    running: bool = True
    mem: float = 60.0
    mem_slope: float = 0.0  # MB/s


class Sim:
    """Synthetic telemetry: `tick()` merges one 5 s sample of every service into the store; the
    fake `sleep` runs `on_sleep(n)` (n = 1, 2, ...) and then ticks once per 5 s slept."""

    def __init__(self) -> None:
        self.rng = random.Random(11)  # noqa: S311 - simulated telemetry noise
        self.store = TelemetryStore(step_s=STEP_S, retention_s=3600)
        self.svc = {s: Svc(p95=BASE_P95[s]) for s in APPS}
        self.t = 0
        self.sleeps = 0
        self.frozen = False  # True: sleeping produces no new samples (collector outage)
        self.on_sleep: Callable[[int], None] | None = None

    def tick(self) -> None:
        ts = T0 + timedelta(seconds=STEP_S * self.t)
        self.t += 1
        prom: dict[str, PromServiceSample] = {}
        containers: list[ContainerSample] = []
        for name, s in self.svc.items():
            s.mem += s.mem_slope * STEP_S
            prom[name] = PromServiceSample(
                name,
                rps=20.0,
                p95_ms=s.p95 * self.rng.uniform(0.97, 1.03),
                error_rate=s.err,
                db_pool_in_use=0.0,
            )
            containers.append(
                ContainerSample(
                    service=name,
                    container=f"sentinel-{name}-1",
                    container_id=f"id-{name}",
                    version="v1",
                    running=s.running,
                    health=s.health if s.running else "down",
                    restarts=0,
                    cpu_pct=8.0,
                    mem_mb=s.mem,
                    mem_pct=s.mem / 2.56,
                )
            )
        self.store.record_prom(PromPoll(ts=ts, services=prom))
        self.store.record_docker(DockerPoll(ts=ts, containers=tuple(containers)))
        self.store.merge(ts, expected=APPS)

    def run(self, n: int) -> None:
        for _ in range(n):
            self.tick()

    @property
    def now(self) -> datetime:
        return T0 + timedelta(seconds=STEP_S * max(0, self.t - 1))

    def clock(self) -> datetime:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        if self.on_sleep is not None:
            self.on_sleep(self.sleeps)
        if not self.frozen:
            self.run(max(1, round(seconds / STEP_S)))


@pytest.fixture(scope="module")
def catalog() -> Catalog:
    return load_catalog(DEFAULT_SERVICES_PATH)


def make(sim: Sim, catalog: Catalog, **kw: Any) -> StoreVerifier:
    return StoreVerifier(sim.store, catalog, clock=sim.clock, sleep=sim.sleep, **kw)


def incident(sim: Sim, service: str, ticks: int = 12, normal: int = 150, **state: Any) -> None:
    """`normal` healthy ticks, then `ticks` with `service` in the given state."""
    sim.run(normal)
    for k, v in state.items():
        setattr(sim.svc[service], k, v)
    sim.run(ticks)


def by_signal(result: VerificationResult) -> dict[tuple[str, str], Any]:
    return {(r.criterion.service, r.criterion.signal): r for r in result.criteria}


# ---- baselines and capture ----------------------------------------------------------------------


def test_capture_takes_latest_values_and_adds_the_user_facing_service(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", p95=400.0, err=0.05)
    pre = make(sim, catalog).capture(["orders"], sim.now)
    assert set(pre.services) == {"orders", "gateway"}
    assert pre.ts == sim.now
    assert pre.services["orders"]["error_rate"] == 0.05
    assert pre.services["orders"]["p95_ms"] == pytest.approx(400.0, rel=0.05)
    assert pre.health == {"orders": "healthy", "gateway": "healthy"}
    flat = pre_action_json(pre)
    assert flat["orders.error_rate"] == 0.05
    assert flat["orders.health"] == "healthy"
    assert flat["ts"] == "2026-12-05T10:13:25Z"


def test_baseline_excludes_the_last_two_minutes_before_the_action(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", ticks=20, p95=400.0)  # 100 s of incident, inside the 120 s guard
    pre = make(sim, catalog).capture(["orders"], sim.now)
    mean, std = pre.baseline["orders"]["p95_ms"]
    assert 76.0 < mean < 84.0
    assert std < 5.0


def test_baseline_ends_before_the_incident_start_when_given(catalog: Catalog) -> None:
    sim = Sim()
    sim.run(150)
    started = sim.now + timedelta(seconds=STEP_S)
    sim.svc["orders"].p95 = 400.0
    sim.run(60)  # 300 s of incident: longer than the default guard
    v = make(sim, catalog)
    polluted = v.capture(["orders"], sim.now).baseline["orders"]["p95_ms"][0]
    clean = v.capture(["orders"], sim.now, incident_start=started).baseline["orders"]["p95_ms"][0]
    assert polluted > 120.0
    assert 76.0 < clean < 84.0


def test_no_history_means_no_baseline_and_slo_targets(catalog: Catalog) -> None:
    sim = Sim()
    sim.run(3)
    v = make(sim, catalog)
    pre = v.capture(["orders"], sim.now)
    assert pre.baseline["orders"] == {}
    crit = {c.signal: c for c in v.criteria_for("restart_service", {"service": "orders"}, "x", pre)}
    assert crit["p95_ms"].target == 400.0
    assert crit["p95_ms"].label == "orders p95 ≤ SLO (400.0 ms)"
    assert crit["error_rate"].target == 0.01
    assert crit["error_rate"].label == "orders error rate ≤ 1% (1.0%)"


# ---- criteria per action ------------------------------------------------------------------------


def pre_with(baseline: Mapping[str, Mapping[str, tuple[float, float]]]) -> PreAction:
    return PreAction(ts=T0, services={}, health={}, baseline=baseline)


def test_restart_criteria_resolve_baseline_targets(catalog: Catalog) -> None:
    pre = pre_with({"orders": {"p95_ms": (83.0, 3.0), "error_rate": (0.002, 0.001)}})
    crit = build_criteria("restart_service", {"service": "orders"}, "orders", pre, catalog)
    assert [(c.service, c.signal, c.op, c.target) for c in crit] == [
        ("orders", "p95_ms", "<=", 103.0),  # max(1.2 x 83 = 99.6, 83 + 20)
        ("orders", "error_rate", "<=", 0.01),  # max(1%, 1.5 x 0.2%)
        ("orders", "health", "==", "healthy"),
        ("orders", "mem_slope", "<=", MEM_SLOPE_STEEP_MB_S),
    ]
    assert crit[0].label == "orders p95 ≤ 1.2\u00d7 baseline (103.0 ms)"
    assert crit[1].label == "orders error rate ≤ max(1%, 1.5\u00d7 baseline) (1.0%)"
    big = pre_with({"orders": {"p95_ms": (200.0, 3.0), "error_rate": (0.012, 0.0)}})
    crit = build_criteria("restart_service", {"service": "orders"}, "orders", big, catalog)
    assert crit[0].target == 240.0
    assert crit[1].target == 0.018


def test_baseline_targets_are_capped_by_the_slo(catalog: Catalog) -> None:
    pre = pre_with({"payments": {"p95_ms": (290.0, 5.0), "error_rate": (0.05, 0.01)}})
    crit = build_criteria("rollback_deployment", {"service": "payments"}, "payments", pre, catalog)
    assert [(c.signal, c.target) for c in crit] == [
        ("p95_ms", 300.0),
        ("error_rate", 0.01),
        ("health", "healthy"),
    ]
    assert crit[0].label == "payments p95 ≤ SLO (300.0 ms)"


def test_scale_actions_verify_against_the_slo(catalog: Catalog) -> None:
    pre = pre_with({"orders": {"p95_ms": (80.0, 3.0), "error_rate": (0.0, 0.0)}})
    for action in ("scale_out", "scale_in"):
        crit = build_criteria(action, {"service": "orders"}, "orders", pre, catalog)
        assert [(c.signal, c.target) for c in crit] == [
            ("p95_ms", 400.0),
            ("error_rate", 0.02),
            ("health", "healthy"),
        ]


def test_isolation_verifies_the_gateway_not_the_isolated_service(catalog: Catalog) -> None:
    crit = build_criteria(
        "isolate_service", {"service": "inventory"}, "inventory", pre_with({}), catalog
    )
    assert {c.service for c in crit} == {"gateway"}
    assert [(c.signal, c.target) for c in crit] == [
        ("p95_ms", 500.0),
        ("error_rate", 0.02),
        ("health", "healthy"),
    ]


def test_unisolate_verifies_gateway_and_the_service(catalog: Catalog) -> None:
    crit = build_criteria(
        "unisolate_service", {"service": "inventory"}, "inventory", pre_with({}), catalog
    )
    assert [(c.service, c.signal) for c in crit] == [
        ("gateway", "p95_ms"),
        ("gateway", "error_rate"),
        ("gateway", "health"),
        ("inventory", "p95_ms"),
        ("inventory", "error_rate"),
        ("inventory", "health"),
    ]
    assert crit[3].target == 250.0


def test_flush_cache_and_notify(catalog: Catalog) -> None:
    crit = build_criteria("flush_cache", {}, "orders", pre_with({}), catalog)
    assert [(c.service, c.signal) for c in crit] == [
        ("orders", "p95_ms"),
        ("orders", "error_rate"),
        ("orders", "health"),
    ]
    assert build_criteria("notify_oncall", {"message": "x"}, "orders", pre_with({}), catalog) == []
    assert not needs_verification("notify_oncall")
    assert needs_verification("restart_service")
    pending = criteria_json(crit)
    assert pending[0]["observed"] is None and pending[0]["passed"] is None


# ---- verify -------------------------------------------------------------------------------------


def restart_recovers(sim: Sim, starting_sleeps: int = 1) -> None:
    """After the action orders is back to normal, `starting` for the first sleeps."""
    o = sim.svc["orders"]
    o.p95, o.err, o.health = BASE_P95["orders"], 0.0, "starting"

    def hook(n: int) -> None:
        if n > starting_sleeps:
            o.health = "healthy"

    sim.on_sleep = hook


async def test_success_after_restart(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", p95=400.0, err=0.05)
    v = make(sim, catalog)
    pre = v.capture(["orders"], sim.now)
    started = sim.now
    restart_recovers(sim)
    result = await v.verify("restart_service", {"service": "orders"}, "orders", pre, window_s=60)
    assert result.outcome == "success", result.reason
    assert all(r.passed for r in result.criteria)
    assert result.reason == "all 4 criteria passed over 60 s"
    assert sim.sleeps == 2 + 12  # two health polls, then twelve 5 s samples
    assert result.started_at == started
    assert result.finished_at == sim.now
    assert set(result.samples) == {
        "orders.p95_ms",
        "orders.error_rate",
        "orders.health",
        "orders.mem_mb",
    }
    assert len(result.samples["orders.p95_ms"]) == 14
    assert result.samples["orders.health"][0][1] == 0.0  # starting
    assert result.samples["orders.health"][-1][1] == 1.0
    obs = by_signal(result)
    assert obs[("orders", "health")].observed == "healthy"
    assert obs[("orders", "p95_ms")].observed == pytest.approx(80.0, rel=0.05)
    assert obs[("orders", "mem_slope")].observed == 0.0
    js = result.as_json()
    assert js["outcome"] == "success"
    assert js["samples"]["orders.error_rate"][0] == ["2026-12-05T10:13:30Z", 0.0]


async def test_failed_when_p95_stays_high(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", p95=400.0)
    v = make(sim, catalog)
    pre = v.capture(["orders"], sim.now)
    restart_recovers(sim)
    sim.svc["orders"].p95 = 300.0  # better than before (400), still far above 1.2x baseline
    result = await v.verify("restart_service", {"service": "orders"}, "orders", pre, window_s=60)
    assert result.outcome == "failed"
    failing = [r for r in result.criteria if not r.passed]
    assert [r.criterion.signal for r in failing] == ["p95_ms"]
    assert result.reason.startswith("failed orders p95 ≤ 1.2\u00d7 baseline")
    assert "observed 3" in result.reason


async def test_worse_when_error_rate_jumps_above_pre_action(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "payments", err=0.008)
    v = make(sim, catalog)
    pre = v.capture(["payments"], sim.now)
    sim.svc["payments"].err = 0.3
    result = await v.verify(
        "rollback_deployment",
        {"service": "payments", "target_version": "v1"},
        "payments",
        pre,
        window_s=60,
    )
    assert result.outcome == "worse"
    assert result.reason.startswith("worse than before the action: payments error_rate 30.0%")
    assert "payments error rate" in result.reason


async def test_not_worse_when_above_slo_but_not_much_worse_than_before(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "payments", err=0.25)
    v = make(sim, catalog)
    pre = v.capture(["payments"], sim.now)
    sim.svc["payments"].err = 0.3  # 1.2x the pre-action value: not "clearly worse"
    result = await v.verify(
        "restart_service", {"service": "payments"}, "payments", pre, window_s=30
    )
    assert result.outcome == "failed"


async def test_worse_when_healthy_service_never_recovers(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", p95=400.0)
    v = make(sim, catalog, health_timeout_s=90)
    pre = v.capture(["orders"], sim.now)
    sim.svc["orders"].health = "unhealthy"
    result = await v.verify("restart_service", {"service": "orders"}, "orders", pre, window_s=60)
    assert result.outcome == "worse"
    assert sim.sleeps == 18  # 90 s / 5 s, no observation window
    assert "orders was healthy" in result.reason
    assert "last: unhealthy" in result.reason
    assert by_signal(result)[("orders", "health")].passed is False


async def test_failed_when_unhealthy_service_never_recovers(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", health="unhealthy")
    v = make(sim, catalog, health_timeout_s=30)
    pre = v.capture(["orders"], sim.now)
    assert pre.health["orders"] == "unhealthy"
    result = await v.verify("restart_service", {"service": "orders"}, "orders", pre, window_s=60)
    assert result.outcome == "failed"
    assert sim.sleeps == 6
    assert result.reason == "not healthy after 30 s: orders (last: unhealthy)"


async def test_down_after_action_is_worse(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", p95=400.0)
    v = make(sim, catalog, health_timeout_s=20)
    pre = v.capture(["orders"], sim.now)
    sim.svc["orders"].running = False
    result = await v.verify("restart_service", {"service": "orders"}, "orders", pre, window_s=60)
    assert result.outcome == "worse"
    assert "last: down" in result.reason


async def test_no_fresh_telemetry_is_failed_not_worse(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", p95=400.0)
    v = make(sim, catalog, health_timeout_s=20)
    pre = v.capture(["orders"], sim.now)
    sim.frozen = True
    result = await v.verify("restart_service", {"service": "orders"}, "orders", pre, window_s=60)
    assert result.outcome == "failed"
    assert "last: no data" in result.reason
    assert result.samples["orders.p95_ms"] == []


async def test_health_dropping_during_the_window_is_worse(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", p95=400.0)
    v = make(sim, catalog)
    pre = v.capture(["orders"], sim.now)
    o = sim.svc["orders"]
    o.p95 = BASE_P95["orders"]

    def hook(n: int) -> None:
        if n == 8:
            o.health = "unhealthy"

    sim.on_sleep = hook
    result = await v.verify("restart_service", {"service": "orders"}, "orders", pre, window_s=60)
    assert result.outcome == "worse"
    assert "orders was healthy, now unhealthy" in result.reason


async def test_isolation_success_while_isolated_service_stays_broken(catalog: Catalog) -> None:
    sim = Sim()
    sim.run(150)
    sim.svc["inventory"].p95, sim.svc["inventory"].health = 2000.0, "unhealthy"
    sim.svc["gateway"].p95 = 700.0
    sim.run(12)
    v = make(sim, catalog)
    pre = v.capture(["inventory"], sim.now)
    sim.svc["gateway"].p95 = 150.0  # circuit open: degraded but fast responses
    result = await v.verify(
        "isolate_service", {"service": "inventory"}, "inventory", pre, window_s=60
    )
    assert result.outcome == "success", result.reason
    assert {r.criterion.service for r in result.criteria} == {"gateway"}
    assert all(k.startswith("gateway.") for k in result.samples)


async def test_isolation_fails_when_gateway_stays_over_slo(catalog: Catalog) -> None:
    sim = Sim()
    sim.run(150)
    sim.svc["gateway"].p95 = 700.0
    sim.run(12)
    v = make(sim, catalog)
    pre = v.capture(["inventory"], sim.now)
    result = await v.verify(
        "isolate_service", {"service": "inventory"}, "inventory", pre, window_s=30
    )
    assert result.outcome == "failed"
    assert result.reason.startswith("failed gateway p95 ≤ SLO (500.0 ms)")


async def test_memory_slope_fails_when_the_leak_continues(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", mem_slope=0.5)
    v = make(sim, catalog)
    pre = v.capture(["orders"], sim.now)
    sim.svc["orders"].mem = 70.0  # new, bigger limit; the leak goes on at 0.5 MB/s
    result = await v.verify(
        "increase_memory_limit", {"service": "orders"}, "orders", pre, window_s=60
    )
    assert result.outcome == "failed"
    failing = [r for r in result.criteria if not r.passed]
    assert [r.criterion.signal for r in failing] == ["mem_slope"]
    assert failing[0].observed == pytest.approx(0.5, abs=0.01)
    assert "memory not climbing" in result.reason


async def test_memory_slope_passes_once_memory_is_flat(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", mem_slope=0.5)
    v = make(sim, catalog)
    pre = v.capture(["orders"], sim.now)
    sim.svc["orders"].mem, sim.svc["orders"].mem_slope = 62.0, 0.0
    result = await v.verify(
        "increase_memory_limit", {"service": "orders"}, "orders", pre, window_s=60
    )
    assert result.outcome == "success", result.reason


def test_slope_helper() -> None:
    pts = [(T0 + timedelta(seconds=5 * i), 60.0 + 2.5 * i) for i in range(6)]
    assert slope_per_s(pts) == pytest.approx(0.5)
    assert slope_per_s(pts[:2]) is None


async def test_progress_called_once_per_sample_with_pending(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", p95=400.0)
    v = make(sim, catalog)
    pre = v.capture(["orders"], sim.now)
    sim.svc["orders"].p95 = BASE_P95["orders"]
    calls: list[Mapping[str, Any]] = []

    async def on_progress(update: Mapping[str, Any]) -> None:
        calls.append(update)

    result = await v.verify(
        "restart_service",
        {"service": "orders"},
        "orders",
        pre,
        window_s=60,
        on_progress=on_progress,
    )
    assert result.outcome == "success"
    assert len(calls) == sim.sleeps == 1 + 12
    assert {c["outcome"] for c in calls} == {"pending"}
    assert calls[0]["phase"] == "waiting_for_health"
    window = [c for c in calls if c["phase"] == "observing"]
    assert [c["elapsed_s"] for c in window] == [5.0 * i for i in range(1, 13)]
    assert {c["window_s"] for c in window} == {60}
    assert all(c["waited_s"] == 5.0 for c in window)
    assert len(window[-1]["samples"]["orders.p95_ms"]) == 13
    assert [c["label"] for c in window[-1]["criteria"]] == [
        r.criterion.label for r in result.criteria
    ]
    assert all(c["passed"] for c in window[-1]["criteria"])


async def test_failing_progress_callback_does_not_break_verification(catalog: Catalog) -> None:
    sim = Sim()
    incident(sim, "orders", ticks=2)
    v = make(sim, catalog)
    pre = v.capture(["orders"], sim.now)

    async def boom(update: Mapping[str, Any]) -> None:
        raise RuntimeError("websocket gone")

    result = await v.verify(
        "restart_service", {"service": "orders"}, "orders", pre, window_s=15, on_progress=boom
    )
    assert result.outcome == "success"


async def test_notify_oncall_has_nothing_to_verify(catalog: Catalog) -> None:
    sim = Sim()
    sim.run(5)
    v = make(sim, catalog)
    pre = v.capture(["orders"], sim.now)
    result = await v.verify("notify_oncall", {"message": "x"}, "orders", pre, window_s=60)
    assert result.outcome == "success"
    assert result.criteria == ()
    assert sim.sleeps == 0
    assert result.reason == "notify_oncall: nothing to verify"


def test_rejects_non_positive_interval(catalog: Catalog) -> None:
    with pytest.raises(ValueError, match="sample_interval_s"):
        StoreVerifier(TelemetryStore(), catalog, sample_interval_s=0)


def test_store_verifier_satisfies_the_contract(catalog: Catalog) -> None:
    verifier: Verifier = StoreVerifier(TelemetryStore(), catalog)  # checked by mypy
    assert verifier.criteria_for("notify_oncall", {}, "orders", pre_with({})) == []
