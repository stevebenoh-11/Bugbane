"""Incident state machine (BUILD_PLAN 6.2) and public id formatting/parsing."""

from __future__ import annotations

import pytest

from sentinel_brain.agents.state_machine import (
    INCIDENT_STATES,
    TRANSITIONS,
    InvalidTransition,
    check_transition,
    is_terminal,
)
from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.ids import format_id, parse_id
from sentinel_brain.correlation.model import TERMINAL_STATES
from sentinel_brain.db import models

NON_TERMINAL = (
    "OPEN",
    "INVESTIGATING",
    "DIAGNOSED",
    "AWAITING_APPROVAL",
    "REMEDIATING",
    "VERIFYING",
)

ALLOWED = [
    ("OPEN", "INVESTIGATING"),
    ("OPEN", "RESOLVED"),
    ("INVESTIGATING", "DIAGNOSED"),
    ("INVESTIGATING", "RESOLVED"),
    ("DIAGNOSED", "AWAITING_APPROVAL"),
    ("DIAGNOSED", "REMEDIATING"),
    ("DIAGNOSED", "RESOLVED"),  # symptoms cleared before any action (D-042)
    ("AWAITING_APPROVAL", "REMEDIATING"),
    ("REMEDIATING", "VERIFYING"),
    ("VERIFYING", "RESOLVED"),
    ("VERIFYING", "INVESTIGATING"),
    *[(s, d) for s in NON_TERMINAL for d in ("ESCALATED", "FAILED")],
]

FORBIDDEN = [
    ("OPEN", "OPEN"),
    ("OPEN", "DIAGNOSED"),
    ("OPEN", "REMEDIATING"),
    ("OPEN", "VERIFYING"),
    ("INVESTIGATING", "REMEDIATING"),
    ("INVESTIGATING", "OPEN"),
    ("DIAGNOSED", "VERIFYING"),
    ("AWAITING_APPROVAL", "RESOLVED"),
    ("AWAITING_APPROVAL", "DIAGNOSED"),
    ("REMEDIATING", "RESOLVED"),
    ("REMEDIATING", "INVESTIGATING"),
    ("VERIFYING", "REMEDIATING"),
    ("VERIFYING", "OPEN"),
]


def test_states_match_db_and_terminal_contract() -> None:
    assert INCIDENT_STATES == models.INCIDENT_STATES
    assert set(TRANSITIONS) == set(INCIDENT_STATES)
    assert {s for s in INCIDENT_STATES if is_terminal(s)} == TERMINAL_STATES
    assert all(TRANSITIONS[s] <= set(INCIDENT_STATES) for s in INCIDENT_STATES)


@pytest.mark.parametrize(("src", "dst"), ALLOWED)
def test_allowed_transitions(src: str, dst: str) -> None:
    check_transition(src, dst)


@pytest.mark.parametrize(("src", "dst"), FORBIDDEN)
def test_forbidden_transitions(src: str, dst: str) -> None:
    with pytest.raises(InvalidTransition, match=f"{src} -> {dst}"):
        check_transition(src, dst)


def test_allowed_list_is_exhaustive() -> None:
    edges = {(s, d) for s, targets in TRANSITIONS.items() for d in targets}
    assert edges == set(ALLOWED)


@pytest.mark.parametrize("terminal", sorted(TERMINAL_STATES))
def test_terminal_states_have_no_exits(terminal: str) -> None:
    assert TRANSITIONS[terminal] == frozenset()
    for dst in INCIDENT_STATES:
        with pytest.raises(InvalidTransition, match="terminal"):
            check_transition(terminal, dst)


def test_unknown_states_are_rejected_and_error_is_value_error() -> None:
    with pytest.raises(InvalidTransition, match="unknown state 'NOPE'"):
        check_transition("NOPE", "RESOLVED")
    with pytest.raises(ValueError, match="unknown state 'resolved'"):
        check_transition("OPEN", "resolved")
    assert not is_terminal("OPEN")


@pytest.mark.parametrize(
    ("prefix", "n", "expected"),
    [
        ("INC", 4, "INC-0004"),
        ("AN", 12, "AN-0012"),
        ("INC", 9999, "INC-9999"),
        ("AN", 12345, "AN-12345"),
    ],
)
def test_format_id(prefix: str, n: int, expected: str) -> None:
    assert format_id(prefix, n) == expected
    assert parse_id(prefix, expected) == n


@pytest.mark.parametrize("raw", ["INC-0004", "inc-4", "Inc-04", "4", "0004", " INC-0004 "])
def test_parse_id_accepts_forms(raw: str) -> None:
    assert parse_id("INC", raw) == 4


@pytest.mark.parametrize(
    "raw",
    ["", "INC-", "AN-0004", "INC-0", "0", "abc", "4.5", "-4", "INC-0004x", "INC--4", "1" * 19],
)
def test_parse_id_rejects_garbage_with_404(raw: str) -> None:
    with pytest.raises(ApiError) as info:
        parse_id("INC", raw)
    assert info.value.status == 404
    assert info.value.code == "not_found"
