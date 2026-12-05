"""Correlation change tracker: Docker events and deploys -> ChangeEvents."""

from __future__ import annotations

from datetime import timedelta

from sentinel_brain.collectors.model import DockerEvent
from sentinel_brain.correlation.changes import ChangeTracker
from sentinel_brain.correlation.model import ChangeEvent
from sentinel_brain.tests.brain_api_support import T0


def _event(
    action: str,
    *,
    service: str | None = "payments",
    seconds: float = 0.0,
    version: str | None = None,
    exit_code: int | None = None,
) -> DockerEvent:
    attrs = {"sentinel.version": version} if version is not None else {}
    return DockerEvent(
        ts=T0 + timedelta(seconds=seconds),
        service=service,
        container=f"sentinel-{service}-1",
        action=action,
        exit_code=exit_code,
        attributes=attrs,
    )


def test_start_with_new_version_is_a_version_change() -> None:
    tracker = ChangeTracker()
    first = tracker.observe(_event("start", version="v1"))
    assert first == ChangeEvent(ts=T0, service="payments", kind="start", detail="started v1")
    died = tracker.observe(_event("die", seconds=10, version="v1", exit_code=0))
    assert died is not None and died.kind == "die"
    change = tracker.observe(_event("start", seconds=11, version="v2"))
    assert change == ChangeEvent(
        ts=T0 + timedelta(seconds=11), service="payments", kind="version_change", detail="v1 → v2"
    )
    again = tracker.observe(_event("start", seconds=20, version="v2"))
    assert again is not None and again.kind == "start"


def test_old_container_dying_after_new_start_does_not_reset_version() -> None:
    tracker = ChangeTracker()
    tracker.observe(_event("start", version="v1"))
    tracker.observe(_event("start", seconds=5, version="v2"))
    tracker.observe(_event("die", seconds=6, version="v1", exit_code=0))
    restarted = tracker.observe(_event("start", seconds=30, version="v2"))
    assert restarted is not None and restarted.kind == "start"


def test_container_actions_map_to_kinds() -> None:
    tracker = ChangeTracker()
    died = tracker.observe(_event("die", exit_code=1))
    assert died is not None and died.kind == "die" and died.detail == "exit 1"
    no_code = tracker.observe(_event("die"))
    assert no_code is not None and no_code.detail == "exit code unknown"
    oom = tracker.observe(_event("oom"))
    assert oom is not None and oom.kind == "oom"
    restart = tracker.observe(_event("restart"))
    assert restart is not None and restart.kind == "restart"
    assert tracker.observe(_event("health_status: unhealthy")) is None
    assert tracker.observe(_event("stop")) is None
    assert tracker.observe(_event("die", service=None, exit_code=1)) is None


def test_recent_filters_by_window_and_is_sorted() -> None:
    tracker = ChangeTracker()
    tracker.observe(_event("die", seconds=0, exit_code=1))
    tracker.observe(_event("restart", seconds=500))
    tracker.observe(_event("oom", service="orders", seconds=300))
    now = T0 + timedelta(seconds=700)
    recent = tracker.recent(now)
    assert [(c.service, c.kind) for c in recent] == [("orders", "oom"), ("payments", "restart")]
    assert [c.kind for c in tracker.recent(now, window_s=250)] == ["restart"]


def test_record_deploy_and_following_start() -> None:
    tracker = ChangeTracker()
    tracker.observe(_event("start", version="v1"))
    deploy = tracker.record_deploy(T0 + timedelta(seconds=60), "payments", "v2")
    assert deploy == ChangeEvent(
        ts=T0 + timedelta(seconds=60), service="payments", kind="deploy", detail="v1 → v2"
    )
    # The container start that the deploy caused is not reported again as a version change.
    started = tracker.observe(_event("start", seconds=65, version="v2"))
    assert started is not None and started.kind == "start"
    first = tracker.record_deploy(T0, "orders", "v3")
    assert first.detail == "v3"
    # A redeploy of the running version (chaos reset) says so (live INC-0015).
    again = tracker.record_deploy(T0 + timedelta(seconds=90), "payments", "v2")
    assert again.detail == "v2 → v2"
    assert deploy in tracker.recent(T0 + timedelta(seconds=120))


def test_memory_is_bounded() -> None:
    tracker = ChangeTracker(max_events=5)
    for i in range(20):
        tracker.observe(_event("restart", seconds=i))
    recent = tracker.recent(T0 + timedelta(seconds=20))
    assert len(recent) == 5
    assert recent[0].ts == T0 + timedelta(seconds=15)


def test_seeded_version_turns_the_next_start_into_a_version_change() -> None:
    # After a brain restart no start event was seen; the running container's label seeds v1.
    tracker = ChangeTracker()
    tracker.seed("payments", "v1")
    tracker.seed("payments", "v9")  # never overrides a known version
    change = tracker.observe(_event("start", seconds=5, version="v2"))
    assert change is not None and (change.kind, change.detail) == ("version_change", "v1 → v2")
    tracker.seed("payments", "v1")
    assert tracker.version("payments") == "v2"


def _deploy_event(seconds: float, version: str, deployed_at: str) -> DockerEvent:
    return DockerEvent(
        ts=T0 + timedelta(seconds=seconds),
        service="payments",
        container="sentinel-payments-1",
        action="start",
        attributes={"sentinel.version": version, "sentinel.deployed_at": deployed_at},
    )


def test_deployed_at_label_backdates_a_version_change() -> None:
    """D-005 (S8): a deploy labelled as 45 min old is no longer a recent change."""
    tracker = ChangeTracker()
    tracker.observe(_event("start", version="v1"))
    old = (T0 - timedelta(minutes=45)).isoformat().replace("+00:00", "Z")
    change = tracker.observe(_deploy_event(3600, "v2", old))
    assert change is not None and change.kind == "version_change"
    assert change.ts == T0 - timedelta(minutes=45)
    now = T0 + timedelta(seconds=3700)
    assert [c.kind for c in tracker.recent(now, window_s=1800)] == []


def test_deployed_at_label_is_ignored_when_invalid_or_in_the_future() -> None:
    for label in ("", "yesterday", "2026-12-05T10:00:00", "2099-01-01T00:00:00Z"):
        tracker = ChangeTracker()
        tracker.observe(_event("start", version="v1"))
        change = tracker.observe(_deploy_event(60, "v2", label))
        assert change is not None and change.ts == T0 + timedelta(seconds=60), label
