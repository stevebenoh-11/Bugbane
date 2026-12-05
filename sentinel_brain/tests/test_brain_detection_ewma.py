"""EWMA z-score baseline: floors, direction, freezing."""

from __future__ import annotations

import pytest

from sentinel_brain.detection.config import EwmaSignalRule
from sentinel_brain.detection.ewma import EwmaBaseline

P95 = EwmaSignalRule(direction="up", min_abs_delta=50, std_floor=5, min_ratio=1.5)
BOTH = EwmaSignalRule(direction="both", min_abs_delta=1, std_floor=0.5)


def _feed(b: EwmaBaseline, values: list[float], rule: EwmaSignalRule = P95) -> None:
    for v in values:
        b.observe("svc", "p95_ms", v, rule, detect=False)


def test_mean_and_std_track_the_series() -> None:
    b = EwmaBaseline(alpha=0.1, z=3.0)
    _feed(b, [10.0, 12.0] * 50)
    stats = b.stats("svc", "p95_ms")
    assert stats is not None
    mean, std, n = stats
    assert mean == pytest.approx(11.0, abs=0.2)
    assert std == pytest.approx(1.0, abs=0.2)
    assert n == 100


def test_small_absolute_moves_never_breach() -> None:
    b = EwmaBaseline(alpha=0.1, z=3.0)
    _feed(b, [5.0] * 40)  # std 0 -> floor 5 ms
    r = b.observe("svc", "p95_ms", 9.0, P95)
    assert not r.breached  # 5 ms -> 9 ms is not an anomaly
    r = b.observe("svc", "p95_ms", 40.0, P95)
    assert r.z > 6 and not r.breached  # z is high but delta < 50 ms
    r = b.observe("svc", "p95_ms", 400.0, P95)
    assert r.breached and r.z > 3


def test_direction_up_ignores_drops_and_both_sees_them() -> None:
    b = EwmaBaseline(alpha=0.1, z=3.0)
    _feed(b, [300.0] * 40)
    assert not b.observe("svc", "p95_ms", 10.0, P95).breached
    b2 = EwmaBaseline(alpha=0.1, z=3.0)
    for _ in range(40):
        b2.observe("svc", "x", 10.0, BOTH, detect=False)
    assert b2.observe("svc", "x", 2.0, BOTH).breached
    assert b2.observe("svc", "x", 18.0, BOTH).breached


def test_min_ratio_guards_slow_services() -> None:
    b = EwmaBaseline(alpha=0.1, z=3.0)
    _feed(b, [300.0] * 40)
    assert not b.observe("svc", "p95_ms", 380.0, P95).breached  # +80 ms but only 1.27x
    assert b.observe("svc", "p95_ms", 500.0, P95).breached


def test_breaching_samples_and_frozen_keys_do_not_move_the_baseline() -> None:
    b = EwmaBaseline(alpha=0.1, z=3.0)
    _feed(b, [40.0] * 40)
    before = b.stats("svc", "p95_ms")
    for _ in range(10):
        assert b.observe("svc", "p95_ms", 900.0, P95).breached
    b.observe("svc", "p95_ms", 60.0, P95, frozen=True)  # recovering but the key is still open
    assert b.stats("svc", "p95_ms") == before
    b.observe("svc", "p95_ms", 900.0, P95, adapt=True)  # re-baselining absorbs even breaches
    after = b.stats("svc", "p95_ms")
    assert after is not None and before is not None and after[0] > before[0]


def test_no_detection_during_warmup_flag() -> None:
    b = EwmaBaseline(alpha=0.1, z=3.0)
    _feed(b, [40.0] * 5)
    r = b.observe("svc", "p95_ms", 900.0, P95, detect=False)
    assert not r.breached
