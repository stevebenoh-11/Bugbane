"""Log anomalies: new ERROR/CRITICAL templates after warm-up, template frequency spikes."""

from __future__ import annotations

from sentinel_brain.tests.detection_support import Sim, opened


def test_new_error_template_after_warmup_is_a_warning() -> None:
    sim = Sim()
    sim.log(1, 1, level="INFO", template="order <NUM> created")
    sim.warm()
    sim.log(2, 3, level="ERROR", template="payment failed for order <NUM>: " + "x" * 300)
    ups = opened(sim.tick(), detector="log")
    assert len(ups) == 1
    c = ups[0].candidate
    assert c.key == ("orders", "log:2", "log") and c.severity == "warning"
    assert 'new ERROR log template "payment failed for order <NUM>: x' in c.explanation
    assert "x" * 200 not in c.explanation  # template quoted truncated to 160 chars
    sim.run(6)
    assert [u.kind for u in sim.updates if u.candidate.detector == "log"] == ["opened", "closed"]


def test_new_critical_template_is_critical_and_info_template_ignored() -> None:
    sim = Sim()
    sim.warm()
    sim.log(3, 1, level="CRITICAL", template="database connection lost")
    sim.log(4, 1, level="INFO", template="cache warmed")
    ups = opened(sim.tick(), detector="log")
    assert [u.candidate.signal for u in ups] == ["log:3"]
    assert ups[0].candidate.severity == "critical"


def test_new_error_template_during_warmup_is_learned_not_reported() -> None:
    sim = Sim()
    sim.run(3)
    sim.log(2, 1, level="ERROR")
    sim.warm()
    sim.log(2, 2, level="ERROR")  # the same template again after warm-up
    sim.run(3)
    assert [u for u in sim.updates if u.candidate.detector == "log"] == []


def test_template_frequency_spike() -> None:
    sim = Sim()
    count = 0
    for _ in range(40):  # baseline: one line per 5 s tick, ~6 per 30 s
        count += 1
        sim.log(7, count, level="ERROR")
        sim.tick()
    assert [u for u in sim.updates if u.candidate.detector == "log"] == []
    for _ in range(4):  # 20 lines per tick: > 5x the baseline
        count += 20
        sim.log(7, count, level="ERROR")
        sim.tick()
    ups = opened(sim.updates, detector="log")
    assert len(ups) == 1
    c = ups[0].candidate
    assert c.signal == "log:7" and c.severity == "warning"
    assert "lines in the last 30 s" in c.explanation
    assert c.baseline_mean is not None and 5 <= c.baseline_mean <= 7


def test_info_template_spike_is_info() -> None:
    sim = Sim()
    count = 0
    for _ in range(40):
        count += 1
        sim.log(8, count, level="INFO", template="GET /orders <NUM>")
        sim.tick()
    for _ in range(4):
        count += 40
        sim.log(8, count, level="INFO", template="GET /orders <NUM>")
        sim.tick()
    ups = opened(sim.updates, detector="log")
    assert len(ups) == 1 and ups[0].candidate.severity == "info"


def test_logs_of_infra_services_are_watched() -> None:
    sim = Sim()
    sim.log(1, 1, service="shop-db", level="INFO", template="checkpoint complete")
    sim.warm()
    sim.log(9, 1, service="shop-db", level="ERROR", template="too many connections")
    ups = opened(sim.tick(), detector="log")
    assert [u.candidate.service for u in ups] == ["shop-db"]
