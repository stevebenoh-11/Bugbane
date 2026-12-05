"""Docker event anomalies: die / oom / unhealthy, hold window, no double counting."""

from __future__ import annotations

from datetime import timedelta

from sentinel_brain.tests.detection_support import Sim, closed, opened


def test_die_with_exit_1_is_critical_immediately_and_closes_after_hold() -> None:
    sim = Sim()
    sim.run(3)
    ev = sim.event("die", exit_code=1)
    ups = opened(sim.tick(), detector="event")
    assert len(ups) == 1
    c = ups[0].candidate
    assert c.key == ("inventory", "container", "event") and c.severity == "critical"
    assert ups[0].started_at == ev.ts
    assert "exit code 1" in c.explanation
    for _ in range(30):
        sim.tick()
    ev_updates = [u for u in sim.updates if u.candidate.detector == "event"]
    assert [u.kind for u in ev_updates] == ["opened", "closed"]  # never double counted
    done = closed(sim.updates, detector="event")[0]
    assert done.ended_at is not None
    held = (done.ended_at - ev.ts).total_seconds()
    assert 60 <= held < 65
    assert done.candidate.details["count"] == 1


def test_recurring_event_extends_the_hold_and_counts() -> None:
    sim = Sim()
    first = sim.event("die", exit_code=1)
    sim.run(6)
    sim.event("die", exit_code=1)
    sim.run(10)
    assert closed(sim.updates, detector="event") == []
    sim.run(6)
    done = closed(sim.updates, detector="event")
    assert len(done) == 1 and done[0].started_at == first.ts
    assert done[0].candidate.details["count"] == 2
    assert len(opened(sim.updates, detector="event")) == 1


def test_event_severities() -> None:
    sim = Sim()
    sim.event("oom", service="orders")
    sim.event("die", service="payments", exit_code=0)
    sim.event("health_status: unhealthy", service="gateway")
    sim.event("health_status: healthy", service="inventory")
    sim.event("start", service="inventory")
    ups = {u.candidate.service: u.candidate for u in opened(sim.tick(), detector="event")}
    assert set(ups) == {"orders", "payments", "gateway"}
    assert ups["orders"].severity == "critical" and "OOM" in ups["orders"].explanation
    assert ups["payments"].severity == "warning"
    assert ups["gateway"].severity == "warning" and ups["gateway"].signal == "health"


def test_die_after_kill_is_an_orderly_stop() -> None:
    sim = Sim()
    t = sim.ts - timedelta(seconds=4)
    sim.event("kill", ts=t, attributes={"signal": "15"})
    sim.event("die", ts=t + timedelta(seconds=1), exit_code=143)
    ups = opened(sim.tick(), detector="event")
    assert len(ups) == 1 and ups[0].candidate.severity == "info"


def test_events_without_service_and_old_events_are_ignored() -> None:
    sim = Sim()
    sim.event("die", exit_code=1)
    sim.tick()
    late = sim.event("die", exit_code=1, ts=sim.ts - timedelta(seconds=600))  # older: replayed
    assert late.ts < sim.ts
    sim.store.record_event(late)
    sim.run(20)
    assert len(opened(sim.updates, detector="event")) == 1
    sim2 = Sim()
    sim2.event("die", service=None, exit_code=1)
    sim2.tick()
    assert sim2.updates == []
