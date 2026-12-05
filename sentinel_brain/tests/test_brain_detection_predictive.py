"""Predictive memory exhaustion (D-004): linear regression -> ETA."""

from __future__ import annotations

import random
import re

import pytest

from sentinel_brain.collectors.model import ServiceSnapshot
from sentinel_brain.detection.config import PredictiveConfig
from sentinel_brain.detection.predictive import linear_fit, predict_memory
from sentinel_brain.tests.detection_support import Sim, at, snapshot

CFG = PredictiveConfig()
LIMIT = 256.0


def _snap(i: int, mem: float, *, with_pct: bool = True) -> ServiceSnapshot:
    if with_pct:
        return snapshot(at(i), mem_mb=mem, mem_pct=mem * 100 / LIMIT)
    return snapshot(at(i), mem_mb=mem)


def _first_fire(series: list[float], *, with_pct: bool = True) -> tuple[int, float] | None:
    """Feed the series tick by tick (window = the last 120 s, as the store returns it)."""
    snaps: list[ServiceSnapshot] = []
    for i, mem in enumerate(series):
        snaps.append(_snap(i, mem, with_pct=with_pct))
        window = [s for s in snaps if (at(i) - s.ts).total_seconds() < CFG.window_s]
        found = predict_memory(at(i), "orders", window, CFG)
        if found is not None:
            assert found.candidate.eta_s is not None
            return i, found.candidate.eta_s
    return None


def test_linear_fit() -> None:
    fit = linear_fit([0.0, 5.0, 10.0, 15.0], [1.0, 2.0, 3.0, 4.0])
    assert fit is not None
    assert fit.slope == pytest.approx(0.2) and fit.r2 == pytest.approx(1.0)
    flat = linear_fit([0.0, 5.0, 10.0], [3.0, 3.0, 3.0])
    assert flat is not None and flat.slope == 0.0 and flat.r2 == 0.0
    assert linear_fit([1.0], [1.0]) is None


def test_ramp_from_start_fires_at_60s_with_accurate_eta() -> None:
    series = [80 + 0.5 * 5 * i for i in range(40)]
    fire = _first_fire(series)
    assert fire is not None
    i, eta = fire
    assert i * 5 == 60  # never before 60 s of data, and right then
    true_eta = (LIMIT - series[i]) / 0.5
    assert eta == pytest.approx(true_eta, rel=0.05)


def test_ramp_after_flat_baseline_fires_within_about_70s() -> None:
    flat = [80.0] * 30  # 150 s of flat memory
    ramp = [80 + 0.5 * 5 * k for k in range(1, 40)]
    fire = _first_fire(flat + ramp)
    assert fire is not None
    i, eta = fire
    seconds_after_start = (i - (len(flat) - 1)) * 5
    assert seconds_after_start <= 70
    true_eta = (LIMIT - (flat + ramp)[i]) / 0.5
    assert eta == pytest.approx(true_eta, rel=0.05)


def test_noisy_ramp_still_fires_and_explains() -> None:
    rng = random.Random(1)  # noqa: S311 - deterministic test data
    series = [80 + 0.5 * 5 * i + rng.gauss(0, 0.8) for i in range(40)]
    snaps = [_snap(i, m) for i, m in enumerate(series)][-25:]
    found = predict_memory(snaps[-1].ts, "orders", snaps, CFG)
    assert found is not None
    c = found.candidate
    assert c.kind == "predicted" and c.detector == "predictive" and c.signal == "mem_mb"
    assert c.severity in {"warning", "critical"}
    assert re.fullmatch(
        r"orders memory rising 0\.[45]\d MB/s \(R²=(0\.9\d|1\.00)\);"
        r" limit 256 MB reached in ~\dm\d\ds\.",
        c.explanation,
    ), c.explanation
    assert c.threshold == pytest.approx(LIMIT)


def test_does_not_fire_before_60s_of_data() -> None:
    steep = [200 + 2.0 * 5 * i for i in range(12)]  # ETA tiny, but only 55 s of data
    assert _first_fire(steep) is None


def test_flat_and_noisy_series_never_fire() -> None:
    rng = random.Random(7)  # noqa: S311 - deterministic test data
    assert _first_fire([80.0] * 60) is None
    assert _first_fire([80 + rng.gauss(0, 3) for _ in range(60)]) is None
    assert _first_fire([200 + rng.gauss(0, 15) for _ in range(60)]) is None
    falling = [200 - 0.5 * 5 * i for i in range(40)]
    assert _first_fire(falling) is None


def test_default_limit_without_mem_pct() -> None:
    series = [80 + 0.5 * 5 * i for i in range(40)]
    fire = _first_fire(series, with_pct=False)
    assert fire is not None and fire[0] * 5 == 60


def test_engine_reports_predicted_anomaly_and_eta_updates() -> None:
    sim = Sim()
    mem = 80.0
    for _ in range(60):
        sim.tick({"orders": {"mem_mb": mem, "mem_pct": mem * 100 / LIMIT}})
        mem += 2.5
    pred = [u for u in sim.updates if u.candidate.detector == "predictive"]
    assert pred[0].kind == "opened" and pred[0].candidate.kind == "predicted"
    assert pred[0].started_at == at(12)
    assert any(u.kind == "updated" for u in pred)  # ETA moved >= 30 s
    etas = [u.candidate.eta_s for u in pred if u.candidate.eta_s is not None]
    assert etas == sorted(etas, reverse=True)
