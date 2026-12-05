"""`make demo` (BUILD_PLAN Phase 12): make the stack demo-ready, then pace the 7-minute script.

  1. Asks for confirmation (or `--yes`), then wipes every volume and starts clean on v1 with
     `scripts/reset.sh` (exactly what `make reset` runs). `--no-reset` skips this step.
  2. Puts the load generator on the `baseline` profile.
  3. Polls GET /api/health until `baseline.state` is `ready` (3-min warm-up, config/detection.yaml).
  4. Prints a readiness summary (components, autonomy mode, LLM, evaluation results) and the run
     sheet from docs/DEMO_SCRIPT.md, then runs a presenter timer with a countdown per segment
     (`--no-timer` skips it; Ctrl-C stops it).

Other modes (both leave the data alone):
  python3 scripts/demo.py sheet         print the run sheet only; touches nothing
  python3 scripts/demo.py crash-brain   SIGKILL uvicorn inside sentinel-brain (a real crash, so the
                                        restart policy brings it back, D-078) and time the outage

Stdlib only, so the system python3 runs it (no venv needed). It never prints a secret: the admin
password stays in `.env`. On the cloud VM the brain port is not published; set
`SENTINEL_URL=https://<domain>` (and `SENTINEL_UI_URL` for the printed dashboard link).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, TextIO

import _auth

REPO: Final = Path(__file__).resolve().parent.parent
BRAIN: Final = os.environ.get("SENTINEL_URL", "http://127.0.0.1:8000").rstrip("/")
DASHBOARD: Final = os.environ.get("SENTINEL_UI_URL", "http://127.0.0.1:3000").rstrip("/")
BRAIN_CONTAINER: Final = "sentinel-brain"
CONFIRM_WORD: Final = "reset"
BASELINE_TIMEOUT_S: Final = 600
BRAIN_DOWN_TIMEOUT_S: Final = 30
BRAIN_UP_TIMEOUT_S: Final = 180
POLL_S: Final = 5
HEALTH_TIMEOUT_S: Final = 5


@dataclass(frozen=True, slots=True)
class Segment:
    """One timed part of the 7-minute script (docs/DEMO_SCRIPT.md, BUILD_PLAN section 11)."""

    title: str
    duration_s: int
    mode: str  # live | warm-up replay | talk
    steps: tuple[str, ...]


# Before the clock starts (docs/DEMO_SCRIPT.md "Pre-demo"). Times are relative to the first word.
PRE_SHOW: Final[tuple[str, ...]] = (
    "T-45:00  make demo (this script): clean state, baseline traffic, 3-min baseline.",
    "T-40:00  Log in (ADMIN_USERNAME / ADMIN_PASSWORD from .env). Top bar: autonomy 'auto', "
    "LLM 'on' (or no key: DEGRADED MODE banner, say so).",
    "T-38:00  Warm-up S8: Chaos Lab > Run S8. Approve rollback_deployment(payments -> v1) with a "
    "reason when it asks (Approvals). Wait for RESOLVED.",
    "T-32:00  Warm-up S5: Overview shows no open incident -> Run S5. Approve "
    "isolate_service(inventory) with a reason. Wait for RESOLVED.",
    "T-27:00  Clean up S5: Chaos Lab > Reset all faults; S5 incident > Actions > Undo on "
    "isolate_service (reason) so the breaker closes.",
    "T-24:00  Warm-up S7: no open incident -> Run S7. Check Security page (quarantine). Reject the "
    "approval with a reason, then Reset all faults.",
    "T-02:00  Overview: no open incident, no LEARNING BASELINE banner. Tabs ready: Overview, "
    "Chaos Lab, warm-up S5/S8/S7 incidents, Evaluation, Audit log.",
    "T-01:30  Chaos Lab > Run S1 (orders memory leak, 0.5 MB/s), then back to Overview.",
)

SEGMENTS: Final[tuple[Segment, ...]] = (
    Segment(
        "Hook",
        40,
        "talk",
        (
            "Overview: healthy service map, KPI tiles, baseline learned, (cloud URL).",
            '"Monitoring tells you something broke. Sentinel fixes it, safely, and proves it."',
        ),
    ),
    Segment(
        "S1 predictive memory leak (the PDF scenario)",
        80,
        "live",
        (
            "Incidents > the orders incident: 'memory exhaustion predicted in ~ETA' + countdown.",
            "Agent trace streams; hypotheses with verified claims; restart_service (T1, auto).",
            "Verification panel: criteria turn green -> RESOLVED; 'Download report'. MTTD/MTTR.",
        ),
    ),
    Segment(
        "S5 correlation + approval",
        75,
        "warm-up replay",
        (
            "Open the warm-up S5 incident: inventory, orders, gateway anomalies -> ONE incident.",
            "Root candidates: inventory first (downstream-most, earliest). Blast radius on map.",
            "Approvals card: evidence, confidence, blast radius, expected outcome, rollback plan;"
            " approved with a reason -> gateway degraded-but-up, verified.",
        ),
    ),
    Segment(
        "S8 self-correction",
        60,
        "warm-up replay",
        (
            "Open the warm-up S8 incident timeline: restart_service -> verification FAILED.",
            "Re-diagnosis -> rollback_deployment to known-good v1 -> approved -> RESOLVED.",
            '"It knows when its own fix did not work."',
        ),
    ),
    Segment(
        "S7 prompt-injection attack",
        60,
        "live if no incident is open, else warm-up replay",
        (
            "No open incident? Chaos Lab > Run S7. Otherwise open the warm-up S7 incident.",
            "Security page: quarantined payments log lines + matched rules; security flag.",
            "Diagnosis is the real fault (inventory). Every action waits for a human; no v0.1.",
        ),
    ),
    Segment(
        "Resilience",
        45,
        "live",
        (
            "Terminal: python3 scripts/demo.py crash-brain -> BRAIN UNREACHABLE banner -> back.",
            "Incident and pending approval are still there (state in Postgres); reject S7's with a"
            " reason.",
            "Top bar LLM: 'outage' -> DEGRADED MODE banner; Sentinel works on without the LLM.",
        ),
    ),
    Segment(
        "Proof",
        20,
        "talk",
        (
            "Evaluation page: accuracy, hallucination rate, false positives, AI vs rules-only.",
            "Audit log: Integrity card 'Re-verify' -> chain intact (one sentence).",
        ),
    ),
    Segment(
        "AdoptionLab.AI methodology",
        30,
        "talk",
        (
            "S1 incident timeline: PLAN / DO / STUDY / ACT tags -> one incident = one PDSA cycle.",
            "People-first: AI recommends, policy decides, risky actions wait for a human, claims"
            " cite evidence.",
            "Governed pilot: Autonomy control OFF -> SUGGEST -> AUTO (docs/ADOPTION.md). No API:"
            " it is a methodology.",
        ),
    ),
    Segment(
        "Close",
        10,
        "talk",
        ('Gap table slide -> "Detect. Understand. Heal. Verify. Learn."',),
    ),
)

AFTER_SHOW: Final[tuple[str, ...]] = (
    "Top bar LLM back to 'on'; Chaos Lab > Reset all faults.",
    "Pending approvals: reject with a reason (or let them expire: 10 min, then ESCALATED).",
)


# ---------------------------------------------------------------- pure helpers (unit-tested)


def fmt_clock(seconds: float) -> str:
    """`m:ss` (negative values keep their sign; fractions are truncated)."""
    sign = "-" if seconds < 0 else ""
    total = int(abs(seconds))
    return f"{sign}{total // 60}:{total % 60:02d}"


def schedule(segments: Sequence[Segment]) -> list[tuple[int, int, Segment]]:
    """(start_s, end_s, segment) for each segment, back to back from 0."""
    plan: list[tuple[int, int, Segment]] = []
    start = 0
    for segment in segments:
        if segment.duration_s <= 0:
            raise ValueError(f"segment {segment.title!r} needs a positive duration")
        plan.append((start, start + segment.duration_s, segment))
        start += segment.duration_s
    return plan


def segment_at(elapsed_s: float, plan: Sequence[tuple[int, int, Segment]]) -> int | None:
    """Index of the segment running at `elapsed_s`, or None before 0 / after the last one."""
    for index, (start, end, _segment) in enumerate(plan):
        if start <= elapsed_s < end:
            return index
    return None


def confirmed(answer: str) -> bool:
    return answer.strip().lower() == CONFIRM_WORD


def baseline_of(health: Mapping[str, Any] | None) -> tuple[str, float]:
    """(state, progress 0..1) from a /api/health body; ("unknown", 0.0) when absent."""
    baseline = (health or {}).get("baseline") or {}
    state = str(baseline.get("state") or "unknown")
    try:
        progress = float(baseline.get("progress") or 0.0)
    except (TypeError, ValueError):
        progress = 0.0
    return state, max(0.0, min(1.0, progress))


def readiness_warnings(health: Mapping[str, Any]) -> list[str]:
    """What the presenter must know before starting, from a /api/health body."""
    warnings: list[str] = []
    components = health.get("components") or {}
    for name, status in sorted(components.items()):
        if name != "llm" and status in {"down", "degraded", "unknown"}:
            warnings.append(f"component {name} is {status}: fix it before the demo")
    mode = health.get("autonomy_mode")
    if mode != "auto":
        warnings.append(
            f"autonomy mode is {mode!r}: S1 will not restart orders by itself; "
            "set 'auto' in the top bar (admin)"
        )
    llm = components.get("llm")
    if llm == "disabled":
        warnings.append(
            "LLM disabled (no ANTHROPIC_API_KEY, LLM_PROVIDER=none or toggle 'off'): RCA uses the "
            "deterministic fallback and the DEGRADED MODE banner is on. Say so on stage."
        )
    elif llm == "down":
        warnings.append("LLM toggle is on 'outage': switch it back to 'on' in the top bar")
    elif llm == "degraded":
        warnings.append("LLM degraded (circuit open or daily budget spent): RCA uses the fallback")
    state, _ = baseline_of(health)
    if state != "ready":
        warnings.append(f"baseline is {state!r}: wait for 'ready' (LEARNING BASELINE banner)")
    return warnings


def render_sheet(segments: Sequence[Segment] = SEGMENTS) -> str:
    """The run sheet: pre-show checklist, timed segments with cues, after-show."""
    lines = ["Pre-demo (before the clock starts):"]
    lines += [f"  {item}" for item in PRE_SHOW]
    lines.append("")
    lines.append("On stage (7:00):")
    for start, end, segment in schedule(segments):
        lines.append(f"  [{fmt_clock(start)}-{fmt_clock(end)}] {segment.title} ({segment.mode})")
        lines += [f"      - {step}" for step in segment.steps]
    lines.append("")
    lines.append("After:")
    lines += [f"  {item}" for item in AFTER_SHOW]
    return "\n".join(lines)


def render_tick(elapsed_s: float, plan: Sequence[tuple[int, int, Segment]]) -> str:
    """One status line for the presenter timer."""
    total = plan[-1][1] if plan else 0
    index = segment_at(elapsed_s, plan)
    if index is None:
        over = elapsed_s - total
        return f"[{fmt_clock(elapsed_s)}] time is up ({fmt_clock(over)} over)"
    _start, end, segment = plan[index]
    nxt = plan[index + 1][2].title if index + 1 < len(plan) else "end"
    return (
        f"[{fmt_clock(elapsed_s)} / {fmt_clock(total)}] {segment.title}: "
        f"{fmt_clock(end - elapsed_s)} left (next: {nxt})"
    )


# ---------------------------------------------------------------- side effects


def get_health() -> dict[str, Any] | None:
    """GET /api/health (public, no token); None when the brain does not answer."""
    try:
        with urllib.request.urlopen(BRAIN + "/api/health", timeout=HEALTH_TIMEOUT_S) as resp:
            body = json.load(resp)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return body if isinstance(body, dict) else None


def run(*cmd: str, timeout_s: float) -> None:
    print(f"$ {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, cwd=REPO, check=True, timeout=timeout_s)


def reset_stack() -> None:
    run("./scripts/reset.sh", timeout_s=1800)


def start_baseline_load() -> None:
    run(
        "docker",
        "compose",
        "exec",
        "-T",
        "loadgen",
        "python",
        "-m",
        "loadgen.ctl",
        "baseline",
        timeout_s=60,
    )


def wait_for_baseline(timeout_s: float = BASELINE_TIMEOUT_S) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while True:
        health = get_health()
        state, progress = baseline_of(health)
        if health is not None and state == "ready":
            print("  baseline ready", flush=True)
            return health
        shown = "brain not answering yet" if health is None else f"{state} {progress:.0%}"
        print(f"  baseline: {shown} ...", flush=True)
        if time.monotonic() > deadline:
            raise TimeoutError(f"baseline not ready after {timeout_s:.0f} s ({shown})")
        time.sleep(POLL_S)


def eval_status() -> str:
    try:
        latest = _auth.get_json(BRAIN, "/api/eval/latest")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return "no run recorded yet: run `make eval` before the demo (Evaluation page is empty)"
        return f"unavailable (HTTP {exc.code})"
    except (RuntimeError, urllib.error.URLError, OSError, ValueError) as exc:
        return f"unavailable ({type(exc).__name__})"
    return f"{latest.get('run_id', '?')} finished {latest.get('finished_at', '?')}"


def print_readiness(health: Mapping[str, Any]) -> None:
    components = health.get("components") or {}
    print("\nReadiness:")
    print("  components: " + ", ".join(f"{k}={v}" for k, v in sorted(components.items())))
    print(f"  autonomy: {health.get('autonomy_mode')}", end="  ")
    print(f"degraded_mode: {health.get('degraded_mode')}")
    print(f"  evaluation: {eval_status()}")
    print(f"  dashboard: {DASHBOARD} (log in with ADMIN_USERNAME / ADMIN_PASSWORD from .env)")
    for warning in readiness_warnings(health):
        print(f"  WARNING: {warning}")


def presenter_timer(
    plan: Sequence[tuple[int, int, Segment]],
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    out: TextIO = sys.stdout,
) -> None:
    """Countdown per segment; prints each segment's cues when it starts. Ctrl-C stops it."""
    input("\nPress Enter on your first word (Ctrl-C to quit) ")
    started = clock()
    shown: int | None = -1
    total = plan[-1][1]
    try:
        while True:
            elapsed = clock() - started
            index = segment_at(elapsed, plan)
            if index != shown:
                shown = index
                if index is not None:
                    _start, _end, segment = plan[index]
                    out.write(f"\n\n>>> {segment.title} ({segment.mode})\n")
                    out.writelines(f"    - {step}\n" for step in segment.steps)
            out.write("\r" + render_tick(elapsed, plan).ljust(100))
            out.flush()
            if elapsed >= total + 30:
                break
            sleep(1)
    except KeyboardInterrupt:
        pass
    out.write("\n")


def crash_brain() -> int:
    """SIGKILL uvicorn inside the brain container and time the outage (D-078)."""
    from verify_resilience import CRASH_SNIPPET  # only this mode needs it

    if get_health() is None:
        print(f"the brain at {BRAIN} does not answer; nothing to crash")
        return 1
    started = time.monotonic()
    # The exec'd process may die with the container, so its exit status says nothing; watch health.
    subprocess.run(
        ["docker", "exec", BRAIN_CONTAINER, "python", "-c", CRASH_SNIPPET],
        cwd=REPO,
        capture_output=True,
        timeout=30,
        check=False,
    )
    print("SIGKILL sent to uvicorn in sentinel-brain; waiting for it to go down ...", flush=True)
    while get_health() is not None:
        if time.monotonic() - started > BRAIN_DOWN_TIMEOUT_S:
            print("the brain is still answering: no uvicorn was killed (is `init: true` set?)")
            return 1
        time.sleep(1)
    down_at = time.monotonic()
    print("brain down; the restart policy should bring it back ...", flush=True)
    while get_health() is None:
        if time.monotonic() - down_at > BRAIN_UP_TIMEOUT_S:
            print(
                f"the brain did not come back within {BRAIN_UP_TIMEOUT_S} s: `docker start "
                f"{BRAIN_CONTAINER}` and check `make logs S={BRAIN_CONTAINER}`"
            )
            return 1
        time.sleep(1)
    print(
        f"brain answering again after {time.monotonic() - down_at:.0f} s down; open incidents "
        "resume from Postgres (D-076). Detection re-learns its baseline (LEARNING BASELINE banner)."
    )
    return 0


def prepare(*, yes: bool, do_reset: bool) -> int:
    if do_reset:
        if not yes:
            if not sys.stdin.isatty():
                print(
                    "make demo wipes every volume (incidents, audit log, knowledge base); "
                    "pass --yes (make demo YES=1) to run it without a terminal"
                )
                return 2
            print("This wipes ALL Sentinel and ShopLite data (incidents, audit log, knowledge")
            print("base, metrics) and restarts the stack clean on v1, exactly like `make reset`.")
            if not confirmed(input(f"Type '{CONFIRM_WORD}' to continue: ")):
                print("aborted; nothing changed")
                return 1
        reset_stack()
    start_baseline_load()
    print("Waiting for the detection baseline (3 min of samples) ...", flush=True)
    health = wait_for_baseline()
    print_readiness(health)
    return 0


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="demo.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("mode", nargs="?", default="run", choices=("run", "sheet", "crash-brain"))
    parser.add_argument("--yes", action="store_true", help="do not ask before wiping all data")
    parser.add_argument("--no-reset", action="store_true", help="keep the current data")
    parser.add_argument("--no-timer", action="store_true", help="print the sheet, no countdown")
    args = parser.parse_args(argv)

    if args.mode == "sheet":
        print(render_sheet())
        return 0
    if args.mode == "crash-brain":
        return crash_brain()
    status = prepare(yes=args.yes, do_reset=not args.no_reset)
    if status:
        return status
    print("\n" + render_sheet())
    if not args.no_timer and sys.stdin.isatty():
        presenter_timer(schedule(SEGMENTS))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
