"""DetectionEngine: persistence filter, lifecycle, SLO/burn rate/health, diurnal noise (S9)."""

from __future__ import annotations

import math
import random
from datetime import timedelta

from sentinel_brain.detection.config import DetectionConfig
from sentinel_brain.detection.model import SEVERITY_RANK, opens_incident
from sentinel_brain.detection.slo import burn_severity
from sentinel_brain.tests.detection_support import T0, Sim, closed, opened

CPU_SPIKE = {"orders": {"cpu_pct": 80.0}}


# ---------- persistence filter ----------
def test_spike_opens_after_exactly_three_abnormal_samples() -> None:
    sim = Sim()
    sim.warm()
    first = sim.ts
    assert opened(sim.tick(CPU_SPIKE)) == []
    assert opened(sim.tick(CPU_SPIKE)) == []
    ups = opened(sim.tick(CPU_SPIKE), detector="ewma")
    assert len(ups) == 1
    u = ups[0]
    assert u.candidate.key == ("orders", "cpu_pct", "ewma")
    assert u.started_at == first  # the first abnormal sample, not the opening tick
    assert u.candidate.severity == "warning"
    assert u.candidate.baseline_mean is not None and abs(u.candidate.baseline_mean - 8.0) < 0.01
    assert u.candidate.threshold is not None and 0 < u.candidate.score <= 1
    assert "orders CPU 80.0%" in u.candidate.explanation
    assert ("orders", "cpu_pct", "ewma") in sim.engine.open_keys()


def test_single_and_double_sample_blips_are_ignored() -> None:
    sim = Sim()
    sim.warm()
    sim.tick(CPU_SPIKE)
    sim.run(5)
    sim.run(2, CPU_SPIKE)
    sim.run(10)
    assert sim.updates == []
    assert sim.engine.open_keys() == frozenset()


def test_anomaly_closes_after_six_normal_samples_and_baseline_not_absorbed() -> None:
    sim = Sim()
    sim.warm()
    sim.run(20, CPU_SPIKE)  # a long anomaly: the baseline must stay frozen at ~8 %
    assert len(opened(sim.updates, detector="ewma")) == 1
    for _ in range(5):
        assert closed(sim.tick(), detector="ewma") == []
    last_normal = sim.ts
    ups = closed(sim.tick(), detector="ewma")
    assert len(ups) == 1
    assert ups[0].ended_at == last_normal
    assert ups[0].candidate.value == 80.0  # the last abnormal candidate
    assert sim.engine.open_keys() == frozenset()
    # the same spike again is detected again, after 3 samples
    sim.run(2, CPU_SPIKE)
    assert len(opened(sim.updates, detector="ewma")) == 1
    sim.tick(CPU_SPIKE)
    again = opened(sim.updates, detector="ewma")
    assert len(again) == 2 and again[1].candidate.baseline_mean is not None
    assert abs(again[1].candidate.baseline_mean - 8.0) < 0.01


def test_no_ewma_anomaly_during_warmup_and_progress() -> None:
    sim = Sim()
    assert sim.engine.warmup_progress(T0) == 0.0
    sim.tick()
    assert sim.engine.warmup_progress(T0 + timedelta(seconds=90)) == 0.5
    assert sim.engine.warmup_progress(T0 + timedelta(seconds=500)) == 1.0
    sim.run(5)
    sim.run(10, CPU_SPIKE)
    assert opened(sim.updates, detector="ewma") == []


def test_traffic_surge_is_a_warning_and_small_rps_moves_info_at_most() -> None:
    sim = Sim()
    sim.warm()
    sim.run(3, {"gateway": {"rps": 100.0}})
    ups = opened(sim.updates, service="gateway", signal="rps")
    assert len(ups) == 1 and ups[0].candidate.severity == "warning"
    assert "surge" in ups[0].candidate.explanation
    sim2 = Sim()
    sim2.warm()
    sim2.run(3, {"gateway": {"rps": 40.0}})  # 2x: unusual but not a surge
    assert all(u.candidate.severity == "info" for u in sim2.updates)


# ---------- SLO, fusion, burn rate, health ----------
S5 = {
    "inventory": {"p95_ms": 800.0},
    "orders": {"p95_ms": 830.0},
    "gateway": {"p95_ms": 850.0},
}


def test_s5_latency_cascade_opens_slo_anomalies_within_three_samples() -> None:
    sim = Sim()
    sim.warm()
    first = sim.ts
    sim.run(3, S5)
    slo = {u.candidate.service: u for u in opened(sim.updates, detector="slo")}
    assert set(slo) == {"inventory", "orders", "gateway"}
    for u in slo.values():
        assert u.candidate.signal == "p95_ms" and u.started_at == first
        assert opens_incident(u.candidate.severity)
    assert slo["inventory"].candidate.severity == "warning"
    assert slo["gateway"].candidate.severity == "critical"  # gateway is a critical service
    assert slo["inventory"].candidate.explanation.startswith(
        "inventory p95 800 ms > SLO 250 ms for 3 samples (baseline 40.0±"
    )
    assert slo["inventory"].candidate.threshold == 250.0
    ewma = {u.candidate.service for u in opened(sim.updates, detector="ewma")}
    assert ewma == {"inventory", "orders", "gateway"}
    assert ("inventory", "p95_ms", "slo") in sim.engine.open_keys()


def test_slo_works_before_warmup_and_escalates_critical_services() -> None:
    sim = Sim()
    sim.run(3, {"payments": {"p95_ms": 400.0}, "orders": {"p95_ms": 500.0}})
    ups = {u.candidate.service: u.candidate for u in opened(sim.updates, detector="slo")}
    assert ups["payments"].severity == "critical"
    assert "critical service" in ups["payments"].explanation
    assert ups["orders"].severity == "warning"


def test_error_rate_slo_ignored_without_traffic() -> None:
    sim = Sim()
    sim.run(5, {"payments": {"error_rate": 0.5, "rps": 0.1}})
    assert opened(sim.updates, service="payments") == []


def test_burn_rate_thresholds() -> None:
    cfg = DetectionConfig().burn_rate
    assert burn_severity(15.0, 6.0, cfg) == "critical"
    assert burn_severity(15.0, 5.9, cfg) == "warning"
    assert burn_severity(6.0, 3.0, cfg) == "warning"
    assert burn_severity(5.9, 10.0, cfg) is None
    assert burn_severity(20.0, 2.9, cfg) is None


def test_burn_rate_escalates_with_the_long_window() -> None:
    sim = Sim()
    sim.warm()
    sim.run(30, {"orders": {"error_rate": 0.5}})
    burn = [u for u in sim.updates if u.candidate.detector == "burn_rate"]
    assert burn and burn[0].kind == "opened" and burn[0].candidate.severity == "warning"
    assert burn[0].candidate.signal == "error_budget"
    assert any(u.kind == "updated" and u.candidate.severity == "critical" for u in burn)
    err = opened(sim.updates, detector="slo", signal="error_rate")
    assert len(err) == 1 and err[0].candidate.severity == "warning"


def test_health_down_and_unhealthy() -> None:
    sim = Sim()
    sim.run(2, {"inventory": {"running": False}, "orders": {"health": "unhealthy"}})
    ups = {u.candidate.service: u.candidate for u in opened(sim.updates, signal="health")}
    assert ups["inventory"].severity == "critical" and "down" in ups["inventory"].explanation
    assert ups["orders"].severity == "warning" and "unhealthy" in ups["orders"].explanation
    sim.run(6)
    assert len(closed(sim.updates, signal="health")) == 2


# ---------- S9: diurnal traffic is not an incident ----------
SHARE = {"gateway": 1.0, "orders": 0.6, "inventory": 0.8, "payments": 0.5}


def test_diurnal_traffic_produces_no_meaningful_anomaly() -> None:
    rng = random.Random(9)  # noqa: S311 - deterministic test data
    sim = Sim()
    for i in range(15 * 12):  # 15 simulated minutes
        level = 1 + 0.6 * math.sin(2 * math.pi * (i * 5) / 300)
        overrides: dict[str, dict[str, object]] = {}
        for svc, share in SHARE.items():
            overrides[svc] = {
                "rps": 20 * share * level * rng.uniform(0.8, 1.2),
                "cpu_pct": 8.5 * level * rng.uniform(0.85, 1.15),
                "p95_ms": max(5.0, rng.gauss(40, 5)),
                "error_rate": 0.0 if rng.random() < 0.9 else rng.uniform(0, 0.004),
                "mem_mb": 80 + rng.gauss(0, 0.5),
                "db_pool_in_use": float(rng.choice([0, 1, 1, 2])),
            }
        sim.tick(overrides)
    loud = [u for u in sim.updates if SEVERITY_RANK[u.candidate.severity] >= 1]
    assert loud == []
    quiet = [u for u in sim.updates if u.candidate.signal in {"p95_ms", "error_rate"}]
    assert quiet == []
    assert len(sim.updates) <= 2, [u.candidate.explanation for u in sim.updates]
