"""Incident state machine (BUILD_PLAN 6.2).

OPEN -> INVESTIGATING -> DIAGNOSED -> [AWAITING_APPROVAL ->] REMEDIATING -> VERIFYING -> RESOLVED,
with VERIFYING -> INVESTIGATING to retry with the next plan, OPEN/INVESTIGATING -> RESOLVED when the
symptoms clear without any action, and ESCALATED / FAILED reachable from every non-terminal state.
Terminal states (RESOLVED, ESCALATED, FAILED) have no exits. The repository checks every
transition with `check_transition` before persisting it.
"""

from __future__ import annotations

from typing import Final, Literal

from sentinel_brain.correlation.model import TERMINAL_STATES

IncidentState = Literal[
    "OPEN",
    "INVESTIGATING",
    "DIAGNOSED",
    "AWAITING_APPROVAL",
    "REMEDIATING",
    "VERIFYING",
    "RESOLVED",
    "ESCALATED",
    "FAILED",
]
INCIDENT_STATES: Final[tuple[IncidentState, ...]] = (
    "OPEN",
    "INVESTIGATING",
    "DIAGNOSED",
    "AWAITING_APPROVAL",
    "REMEDIATING",
    "VERIFYING",
    "RESOLVED",
    "ESCALATED",
    "FAILED",
)

_GIVE_UP: Final = frozenset({"ESCALATED", "FAILED"})

TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    "OPEN": frozenset({"INVESTIGATING", "RESOLVED"}) | _GIVE_UP,
    "INVESTIGATING": frozenset({"DIAGNOSED", "RESOLVED"}) | _GIVE_UP,
    # DIAGNOSED -> RESOLVED: symptoms cleared before any action was taken (D-042).
    "DIAGNOSED": frozenset({"AWAITING_APPROVAL", "REMEDIATING", "RESOLVED"}) | _GIVE_UP,
    "AWAITING_APPROVAL": frozenset({"REMEDIATING"}) | _GIVE_UP,
    "REMEDIATING": frozenset({"VERIFYING"}) | _GIVE_UP,
    "VERIFYING": frozenset({"RESOLVED", "INVESTIGATING"}) | _GIVE_UP,
    "RESOLVED": frozenset(),
    "ESCALATED": frozenset(),
    "FAILED": frozenset(),
}


class InvalidTransition(ValueError):
    """Raised for a state change the incident state machine does not allow."""

    def __init__(self, src: str, dst: str, reason: str) -> None:
        super().__init__(f"invalid incident transition {src} -> {dst}: {reason}")
        self.src = src
        self.dst = dst


def is_terminal(state: str) -> bool:
    return state in TERMINAL_STATES


def check_transition(src: str, dst: str) -> None:
    """Raise InvalidTransition unless `src -> dst` is an allowed edge."""
    if src not in TRANSITIONS:
        raise InvalidTransition(src, dst, f"unknown state {src!r}")
    if dst not in TRANSITIONS:
        raise InvalidTransition(src, dst, f"unknown state {dst!r}")
    if is_terminal(src):
        raise InvalidTransition(src, dst, f"{src} is terminal")
    if dst not in TRANSITIONS[src]:
        allowed = ", ".join(sorted(TRANSITIONS[src]))
        raise InvalidTransition(src, dst, f"allowed from {src}: {allowed}")


__all__ = [
    "INCIDENT_STATES",
    "TRANSITIONS",
    "IncidentState",
    "InvalidTransition",
    "check_transition",
    "is_terminal",
]
