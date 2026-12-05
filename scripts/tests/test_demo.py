"""Pure helpers of scripts/demo.py (`make demo`). No stack, no network."""

from __future__ import annotations

import io
from itertools import pairwise
from typing import Any

import demo
import pytest


def _health(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "status": "ok",
        "components": {
            "brain": "ok",
            "db": "ok",
            "executor": "ok",
            "prometheus": "ok",
            "collectors": "ok",
            "llm": "ok",
        },
        "autonomy_mode": "auto",
        "degraded_mode": False,
        "baseline": {"state": "ready", "progress": 1.0},
    }
    body.update(overrides)
    return body


def test_script_lasts_exactly_seven_minutes() -> None:
    plan = demo.schedule(demo.SEGMENTS)
    assert plan[0][0] == 0
    assert plan[-1][1] == 7 * 60
    for (_, end, _seg), (start, _, _next) in pairwise(plan):
        assert end == start


def test_schedule_rejects_non_positive_duration() -> None:
    with pytest.raises(ValueError, match="positive"):
        demo.schedule([demo.Segment("x", 0, "talk", ())])


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(0, "0:00"), (5, "0:05"), (59.9, "0:59"), (60, "1:00"), (420, "7:00"), (-75, "-1:15")],
)
def test_fmt_clock(seconds: float, text: str) -> None:
    assert demo.fmt_clock(seconds) == text


def test_segment_at_boundaries() -> None:
    plan = demo.schedule(demo.SEGMENTS)
    assert demo.segment_at(-1, plan) is None
    assert demo.segment_at(0, plan) == 0
    assert demo.segment_at(39.9, plan) == 0
    assert demo.segment_at(40, plan) == 1  # S1 starts at 0:40 (BUILD_PLAN section 11)
    assert demo.segment_at(419.9, plan) == len(plan) - 1
    assert demo.segment_at(420, plan) is None


def test_confirmation_needs_the_exact_word() -> None:
    assert demo.confirmed("reset")
    assert demo.confirmed("  RESET\n")
    assert not demo.confirmed("y")
    assert not demo.confirmed("")


@pytest.mark.parametrize(
    ("health", "expected"),
    [
        (None, ("unknown", 0.0)),
        ({}, ("unknown", 0.0)),
        ({"baseline": {"state": "learning", "progress": 0.42}}, ("learning", 0.42)),
        ({"baseline": {"state": "ready", "progress": 1.7}}, ("ready", 1.0)),
        ({"baseline": {"state": "learning", "progress": "x"}}, ("learning", 0.0)),
    ],
)
def test_baseline_of(health: dict[str, Any] | None, expected: tuple[str, float]) -> None:
    assert demo.baseline_of(health) == expected


def test_ready_stack_has_no_warnings() -> None:
    assert demo.readiness_warnings(_health()) == []


def test_warnings_name_each_problem() -> None:
    health = _health(
        autonomy_mode="suggest",
        baseline={"state": "learning", "progress": 0.5},
    )
    health["components"] = {**health["components"], "executor": "down", "llm": "disabled"}
    text = "\n".join(demo.readiness_warnings(health))
    assert "executor is down" in text
    assert "autonomy mode is 'suggest'" in text
    assert "LLM disabled" in text
    assert "DEGRADED MODE" in text
    assert "baseline is 'learning'" in text


def test_llm_outage_toggle_is_flagged() -> None:
    health = _health()
    health["components"] = {**health["components"], "llm": "down"}
    assert any("outage" in w for w in demo.readiness_warnings(health))


def test_sheet_lists_every_segment_with_its_time() -> None:
    sheet = demo.render_sheet()
    assert "[0:00-0:40] Hook" in sheet
    assert "[0:40-2:00] S1" in sheet
    assert "[6:20-6:50] AdoptionLab.AI methodology" in sheet
    assert "[6:50-7:00] Close" in sheet
    assert "Run S1" in sheet
    assert "ADMIN_PASSWORD" in sheet  # names the key, never a value


def test_render_tick_counts_down_and_overruns() -> None:
    plan = demo.schedule(demo.SEGMENTS)
    assert demo.render_tick(50, plan).startswith("[0:50 / 7:00] S1")
    assert "1:10 left" in demo.render_tick(50, plan)
    assert "time is up (0:05 over)" in demo.render_tick(425, plan)


def test_presenter_timer_prints_each_segment_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("builtins.input", lambda _prompt="": "")
    plan = demo.schedule(
        [demo.Segment("A", 2, "talk", ("say a",)), demo.Segment("B", 1, "live", ("do b",))]
    )
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    out = io.StringIO()
    demo.presenter_timer(plan, clock=lambda: now[0], sleep=sleep, out=out)
    text = out.getvalue()
    assert text.count(">>> A (talk)") == 1
    assert text.count(">>> B (live)") == 1
    assert "- say a" in text
    assert "time is up" in text
