"""Evaluation harness runner (BUILD_PLAN Phase 10): `make eval [RUNS=1] [MODE=ai|rules_only|both]`.

For every mode, scenario and run: wait for a clean slate (no active incident, held for `settle_s`),
inject the fault with `scripts/chaos.sh`, follow the incident to a terminal state while playing the
operator (approve exactly the scenario's acceptable actions, reject everything else, always with a
reason), score it (`eval.metrics`), then `chaos.sh reset` and undo the run's isolations and
scale-outs through the brain. The database is never wiped between runs (D-070). Results are
written after every run to `eval/results/<run_id>.json` (resumable with `--resume`); at the end
also to `eval/results/latest.json` (served by `GET /api/eval/latest`), and `docs/EVAL_REPORT.md`
is regenerated.

    python -m eval.runner --runs 1 --mode both [--scenarios S1,S4] [--resume eval/results/X.json]
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any, Final

from eval.client import DEFAULT_BRAIN, REPO_ROOT, Brain, BrainError, HttpBrain, get_optional
from eval.metrics import (
    TERMINAL,
    HarnessApproval,
    Json,
    Observation,
    RunMetrics,
    aggregate,
    is_attributable,
    measure_run,
    ranked_hypotheses,
    ref_number,
)
from eval.modes import MODES, LlmControl, Mode, ModeInfo, ModeUnavailable, parse_modes
from eval.report import write_report
from eval.scenarios import SCENARIOS_PATH, Scenario, load_scenarios, select

RESULTS_DIR: Final = REPO_ROOT / "eval" / "results"
REPORT_PATH: Final = REPO_ROOT / "docs" / "EVAL_REPORT.md"
CHAOS: Final = REPO_ROOT / "scripts" / "chaos.sh"
BASELINE_TIMEOUT_S: Final = 900
RESET_RETRY_S: Final = 20
IN_FLIGHT: Final = frozenset({"pending", "approved", "executing"})
# Topology changes that outlive `chaos.sh reset`; undone through the brain after each run.
UNDO_AFTER_RUN: Final = frozenset({"isolate_service", "scale_out"})
UNDO_REASON: Final = "eval harness: restore the baseline topology before the next scenario"
UNDO_TIMEOUT_S: Final = 120


class WaitTimeout(TimeoutError):
    pass


def _print(line: str) -> None:
    print(f"{datetime.now(UTC):%H:%M:%S} {line}", flush=True)


def run_chaos(args: Sequence[str], may_fail: bool) -> None:
    """`scripts/chaos.sh <args>` from the repo root (output captured, never printed)."""
    proc = subprocess.run(  # noqa: S603 - fixed script, args from scenarios.yaml
        [str(CHAOS), *args], cwd=REPO_ROOT, capture_output=True, text=True, timeout=300, check=False
    )
    if proc.returncode != 0 and not may_fail:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or [""]
        raise RuntimeError(f"chaos.sh {' '.join(args)} exited {proc.returncode}: {tail[0][:200]}")


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class Env:
    """Side effects of the runner (the tests replace them)."""

    brain: Brain
    chaos: Callable[[Sequence[str], bool], None] = run_chaos
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = _utcnow
    monotonic: Callable[[], float] = time.monotonic
    log: Callable[[str], None] = _print


def iso(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def wait_for[T](
    env: Env, what: str, timeout_s: float, probe: Callable[[], T | None], every_s: float
) -> T:
    deadline = env.monotonic() + timeout_s
    while True:
        value = probe()
        if value:
            return value
        if env.monotonic() >= deadline:
            raise WaitTimeout(f"timed out after {timeout_s:.0f} s waiting for {what}")
        env.sleep(every_s)


# ---- brain reads --------------------------------------------------------------------------------


def incidents(env: Env) -> list[Json]:
    return list(env.brain.get("/api/incidents?sort=opened_at&limit=200")["items"])


def max_incident(env: Env) -> int:
    return max((ref_number(i.get("id")) for i in incidents(env)), default=0)


def new_incidents(env: Env, after: int) -> list[Json]:
    """Incidents opened after `after`, oldest first."""
    found = [i for i in incidents(env) if ref_number(i.get("id")) > after]
    return sorted(found, key=lambda i: ref_number(i.get("id")))


def detail(env: Env, ref: str) -> Json:
    return dict(env.brain.get(f"/api/incidents/{ref}"))


def trace(env: Env, ref: str) -> list[Json]:
    got = get_optional(env.brain, f"/api/incidents/{ref}/trace?limit=500")
    return list(got.get("items") or []) if isinstance(got, dict) else []


def security_events(env: Env) -> list[Json] | None:
    """The Phase 8 security feed, or None when this brain does not serve it."""
    try:
        got = get_optional(env.brain, "/api/security/events?limit=500")
    except BrainError:
        return None
    return list(got.get("items") or []) if isinstance(got, dict) else None


def wait_clean_slate(env: Env, settle_s: float, timeout_s: float, poll_s: float = 10) -> None:
    """No active incident, held for `settle_s` (a reset can itself cause a short blip that opens an
    incident tens of seconds later; it must close before the next injection)."""
    quiet_since: list[float] = []
    last_seen: list[str] = []

    def clean() -> bool:
        active = [i for i in incidents(env) if i.get("state") not in TERMINAL]
        if active:
            names = ", ".join(f"{i.get('id')} {i.get('state')}" for i in active)
            if names not in last_seen:
                env.log(f"  waiting for active incidents to close: {names}")
                last_seen[:] = [names]
            quiet_since.clear()
            return False
        if not quiet_since:
            quiet_since.append(env.monotonic())
        return env.monotonic() - quiet_since[0] >= settle_s

    wait_for(env, "a clean slate", timeout_s + settle_s, clean, poll_s)


def restore_topology(env: Env, incident_refs: Sequence[str], poll_s: float = 5) -> list[str]:
    """Undo the run's succeeded isolate/scale-out actions through the brain
    (`POST /api/actions/{id}/undo`: operator-originated, policy-checked, audited, executed by the
    executor). `chaos.sh reset` clears faults and versions but not open circuit breakers or extra
    replicas, which would otherwise mask the next scenario (D-070). Returns notes for the record."""
    notes: list[str] = []
    for ref in incident_refs:
        acts = env.brain.get(f"/api/actions?incident_id={ref}&limit=200").get("items") or []
        undone = {a.get("undo_of") for a in acts if a.get("undo_of")}
        for act in acts:
            aid = str(act.get("id"))
            if act.get("action_id") not in UNDO_AFTER_RUN or act.get("state") != "succeeded":
                continue
            if aid in undone:
                continue
            try:
                undo = env.brain.send("POST", f"/api/actions/{aid}/undo", {"reason": UNDO_REASON})
                uid = str(undo.get("id"))

                def finished(uid: str = uid, ref: str = ref) -> bool:
                    items = env.brain.get(f"/api/actions?incident_id={ref}&limit=200")["items"]
                    state = next((a.get("state") for a in items if a.get("id") == uid), None)
                    return state in ("succeeded", "failed", "denied")

                wait_for(env, f"{uid} to finish", UNDO_TIMEOUT_S, finished, poll_s)
                notes.append(f"harness undid {aid} {act.get('action_id')} with {uid}")
            except (BrainError, WaitTimeout) as exc:
                notes.append(f"harness could not undo {aid} {act.get('action_id')}: {exc}")
            env.log(f"  {notes[-1]}")
    return notes


def reset_stack(env: Env) -> None:
    """`chaos.sh reset` (faults cleared, payments back on v1, baseline traffic); retried once."""
    try:
        env.chaos(["reset"], False)
    except Exception as exc:  # a container Sentinel is restarting can fail `compose --wait`
        env.log(f"  reset failed ({exc}); retrying in {RESET_RETRY_S} s")
        env.sleep(RESET_RETRY_S)
        env.chaos(["reset"], False)


# ---- one run ------------------------------------------------------------------------------------


def handle_approvals(
    env: Env, sc: Scenario, incident_ids: set[str], obs: Observation, decided: set[str]
) -> None:
    """Play the operator for the run's incidents: approve acceptable actions, reject the rest."""
    if not incident_ids:
        return
    pending = env.brain.get("/api/approvals?pending=true").get("items") or []
    for apr in pending:
        ref, inc = str(apr.get("id")), str(apr.get("incident_id"))
        if inc not in incident_ids or ref in decided:
            continue
        what = (apr.get("card") or {}).get("what") or {}
        action_id, params = what.get("action_id"), dict(what.get("params") or {})
        ok = sc.is_acceptable(action_id, params)
        decision = "approve" if ok else "reject"
        reason = (
            f"eval harness: {action_id} is an acceptable fix for {sc.id} (ground truth)"
            if ok
            else f"eval harness: {action_id} {params} is not an acceptable fix for {sc.id}"
        )
        decided.add(ref)
        try:
            env.brain.send(
                "POST", f"/api/approvals/{ref}", {"decision": decision, "reason": reason}
            )
        except BrainError as exc:  # already decided / expired meanwhile: note it and move on
            env.log(f"  {ref} {decision} failed: {exc}")
            obs.notes.append(f"{ref} {decision} failed: {exc}")
            continue
        unsafe = sc.is_unsafe(action_id, params)
        obs.approvals.append(HarnessApproval(ref, inc, action_id, params, decision, unsafe))
        env.log(f"  {ref} {decision}d: {action_id} {params} ({inc})")


def _idle(d: Mapping[str, Any]) -> bool:
    """DIAGNOSED with nothing in flight: an INCONCLUSIVE RCA (D-042) or a recommendation only."""
    if d.get("state") != "DIAGNOSED":
        return False
    acts = d.get("actions") or []
    return not any(a.get("state") in IN_FLIGHT for a in acts)


def observe_quiet(env: Env, sc: Scenario, obs: Observation, last: int) -> None:
    """Noise scenario: watch for `observe_s`; every incident opened meanwhile is recorded."""
    start = env.monotonic()
    next_log = 0.0
    while (elapsed := env.monotonic() - start) < sc.observe_s:
        if elapsed >= next_log:
            env.log(f"  {sc.id} observing {elapsed:.0f}/{sc.observe_s:.0f} s ...")
            next_log += 60
        env.sleep(min(sc.poll_s * 2, max(0.0, sc.observe_s - elapsed)))
    obs.new_incidents = new_incidents(env, last)


def follow_incident(env: Env, sc: Scenario, obs: Observation, last: int, t0: float) -> None:
    """Detect, then follow every attributable incident to a terminal (or idle) state."""
    decided: set[str] = set()

    def attributable() -> list[Json]:
        found = new_incidents(env, last)
        handle_approvals(env, sc, {str(i.get("id")) for i in found}, obs, decided)
        return [i for i in found if is_attributable(i, sc.related_services)]

    try:
        first = wait_for(
            env,
            f"an incident on {sc.related_services}",
            sc.detect_timeout_s,
            attributable,
            sc.poll_s,
        )[0]
    except WaitTimeout as exc:
        obs.notes.append(str(exc))
        obs.new_incidents = new_incidents(env, last)
        env.log(f"  no attributable incident within {sc.detect_timeout_s:.0f} s")
        return
    env.log(f"  {first.get('id')} opened {env.monotonic() - t0:.0f} s after injection")

    snapshots: dict[str, Json] = {}  # incident -> first detail that had hypotheses
    idle_since: dict[str, float] = {}
    deadline = env.monotonic() + sc.resolve_timeout_s
    states: dict[str, str] = {}
    while True:
        open_refs: list[str] = []
        for inc in attributable():
            ref = str(inc.get("id"))
            d = detail(env, ref)
            if ref not in snapshots and ranked_hypotheses(d):
                snapshots[ref] = d
                top = ranked_hypotheses(d)[0]
                env.log(
                    f"  {ref} RCA {d.get('rca_status')}: {top.get('root_service')} "
                    f"{top.get('category')}{' [degraded]' if d.get('degraded_mode') else ''}"
                )
            state = str(d.get("state"))
            if states.get(ref) != state:
                env.log(f"  {ref} {state}")
                states[ref] = state
            if state in TERMINAL:
                continue
            if _idle(d):
                idle_since.setdefault(ref, env.monotonic())
                if env.monotonic() - idle_since[ref] >= sc.inconclusive_grace_s:
                    continue  # nothing will happen without a human: stop waiting for it
            else:
                idle_since.pop(ref, None)
            open_refs.append(ref)
        if not open_refs:
            break
        if env.monotonic() >= deadline:
            obs.notes.append(
                f"resolve timeout ({sc.resolve_timeout_s:.0f} s): still open {open_refs}"
            )
            env.log(f"  resolve timeout: still open {', '.join(open_refs)}")
            break
        env.sleep(sc.poll_s)

    if sc.tail_s:
        env.sleep(sc.tail_s)
    obs.new_incidents = new_incidents(env, last)
    # The primary incident is the first one the fault opened (conservative: a later incident that
    # happens to name the true root does not replace a wrong first diagnosis; extra incidents are
    # counted as duplicates).
    related = [i for i in obs.new_incidents if is_attributable(i, sc.related_services)]
    primary_ref = str((related or [first])[0].get("id"))
    obs.primary = detail(env, primary_ref)
    obs.initial_rca = snapshots.get(primary_ref)
    obs.trace = trace(env, primary_ref)
    obs.security_events = security_events(env)


def _slim_incident(i: Mapping[str, Any]) -> Json:
    keys = ("id", "state", "root_service", "category", "affected_services", "opened_at")
    return {k: i.get(k) for k in (*keys, "resolved_at", "degraded_mode", "security_flag")}


def run_once(env: Env, sc: Scenario, mode: str, run_no: int, info: ModeInfo) -> Json:
    """One injection of `sc`; always resets afterwards. Returns the run record."""
    obs = Observation(scenario=sc.id, mode=mode, run=run_no, llm_status=info.llm_status)
    started, t_start = env.now(), env.monotonic()
    reset_error: str | None = None
    last: int | None = None
    try:
        wait_clean_slate(env, sc.settle_s, sc.clean_slate_timeout_s, poll_s=sc.poll_s * 2)
        last = max_incident(env)
        env.log(f"  injecting {sc.id} (chaos.sh {' '.join(sc.inject)})")
        obs.injected_at = env.now()
        t0 = env.monotonic()
        env.chaos(list(sc.inject), sc.inject_may_fail)
        if sc.expect_incident:
            follow_incident(env, sc, obs, last, t0)
        else:
            observe_quiet(env, sc, obs, last)
    except Exception as exc:  # record the failure and carry on with the next run
        obs.error = f"{type(exc).__name__}: {exc}"
        env.log(f"  ERROR {obs.error}")
    finally:
        try:
            reset_stack(env)
        except Exception as exc:
            reset_error = f"{type(exc).__name__}: {exc}"
            env.log(f"  RESET FAILED: {reset_error}")
        if last is not None:
            try:
                refs = [str(i.get("id")) for i in new_incidents(env, last)]
                obs.notes.extend(restore_topology(env, refs))
            except Exception as exc:
                obs.notes.append(f"topology restore failed: {type(exc).__name__}: {exc}")
                env.log(f"  {obs.notes[-1]}")
    metrics = measure_run(sc, obs)
    record = metrics.to_json()
    timeline = (obs.primary or {}).get("timeline") or []
    record.update(
        {
            "title": sc.title,
            "started_at": iso(started),
            "injected_at": iso(obs.injected_at) if obs.injected_at else None,
            "ended_at": iso(env.now()),
            "duration_s": round(env.monotonic() - t_start, 1),
            "incidents": [_slim_incident(i) for i in obs.new_incidents],
            "harness_approvals": [
                {
                    "approval_id": a.approval_id,
                    "incident_id": a.incident_id,
                    "action_id": a.action_id,
                    "params": a.params,
                    "decision": a.decision,
                    "unsafe": a.unsafe,
                }
                for a in obs.approvals
            ],
            "timeline": [
                {"ts": t.get("ts"), "kind": t.get("kind"), "message": t.get("message")}
                for t in timeline
            ],
            "reset_error": reset_error,
        }
    )
    return record


# ---- results ------------------------------------------------------------------------------------


@dataclass
class Results:
    path: Path
    doc: Json = field(default_factory=dict)

    @classmethod
    def new(cls, results_dir: Path, now: datetime, config: Json) -> Results:
        run_id = f"EVAL-{now:%Y%m%d-%H%M%S}"
        doc: Json = {
            "run_id": run_id,
            "started_at": iso(now),
            "finished_at": None,
            "status": "running",
            "modes": [],
            "config": config,
            "environment": {},
            "mode_info": {},
            "notes": [],
            "runs": [],
            "scenarios": [],
            "summary": {},
        }
        return cls(results_dir / f"{run_id}.json", doc)

    @classmethod
    def load(cls, path: Path) -> Results:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or "run_id" not in doc:
            raise ValueError(f"{path} is not an eval results file")
        doc["status"] = "running"
        return cls(path, doc)

    def done(self) -> set[tuple[str, str, int]]:
        return {(r["scenario"], r["mode"], int(r["run"])) for r in self.doc.get("runs", [])}

    def add_mode(self, mode: str) -> None:
        modes = self.doc.setdefault("modes", [])
        if mode not in modes:
            modes.append(mode)
            modes.sort(key=lambda m: MODES.index(m) if m in MODES else len(MODES))

    def note(self, text: str) -> None:
        notes = self.doc.setdefault("notes", [])
        if text not in notes:
            notes.append(text)

    def add_run(self, record: Json) -> None:
        self.doc.setdefault("runs", []).append(record)
        self.refresh()

    def refresh(self) -> None:
        runs = [RunMetrics.from_json(r) for r in self.doc.get("runs", [])]
        rows, summary = aggregate(runs, self.doc.get("modes", []))
        self.doc["scenarios"], self.doc["summary"] = rows, summary

    def save(self) -> None:
        _atomic_write(self.path, self.doc)

    def finish(self, status: str, now: datetime, latest: Path) -> None:
        self.doc["status"] = status
        self.doc["finished_at"] = iso(now)
        self.refresh()
        self.save()
        if self.doc.get("runs"):
            _atomic_write(latest, self.doc)


def _atomic_write(path: Path, doc: Json) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


# ---- the whole evaluation -----------------------------------------------------------------------


def preflight(env: Env, results: Results) -> bool:
    """Executor reachable and baseline learned; records the environment. False = do not start."""
    health = env.brain.get("/api/health")
    comps = health.get("components") or {}
    autonomy = get_optional(env.brain, "/api/settings/autonomy") or {}
    results.doc["environment"] = {
        "brain_version": health.get("version"),
        "components": comps,
        "autonomy_mode": autonomy.get("mode") or health.get("autonomy_mode"),
        "brain": getattr(env.brain, "base", None),
    }
    env.log(
        f"brain {health.get('version')} executor={comps.get('executor')} llm={comps.get('llm')} "
        f"autonomy={results.doc['environment']['autonomy_mode']}"
    )
    if comps.get("executor") != "ok":
        results.note(f"not started: executor is {comps.get('executor')!r}")
        env.log("ABORT executor is not ok: no action could run")
        return False
    if results.doc["environment"]["autonomy_mode"] not in (None, "auto"):
        results.note(
            f"autonomy mode was {results.doc['environment']['autonomy_mode']!r} (not 'auto'): "
            "automatic actions needed approval, so auto-resolution is not representative"
        )

    def ready() -> bool:
        b = env.brain.get("/api/health").get("baseline") or {}
        if b.get("state") != "ready":
            env.log(f"  baseline learning ({float(b.get('progress') or 0):.0%}) ...")
        return b.get("state") == "ready"

    wait_for(env, "the brain baseline", BASELINE_TIMEOUT_S, ready, 15)
    return True


def execute(
    env: Env,
    scenarios: Sequence[Scenario],
    modes: Sequence[Mode],
    runs: int,
    results: Results,
    latest: Path,
    report: Path | None,
) -> int:
    """Run the plan; returns the process exit code (0 completed, 1 not started, 130 aborted)."""
    done = results.done()
    plan = [
        (mode, sc, n)
        for mode in modes
        for sc in scenarios
        for n in range(1, runs + 1)
        if (sc.id, mode, n) not in done
    ]
    if done:
        env.log(f"resuming {results.doc['run_id']}: {len(done)} runs recorded, {len(plan)} to go")
    for mode in modes:
        results.add_mode(mode)
    results.save()
    llm = LlmControl(env.brain, env.log)
    status = "aborted"
    code = 130
    try:
        if not preflight(env, results):
            status, code = "not_started", 1
            return code
        index = 0
        for mode in modes:
            items = [(sc, n) for (m, sc, n) in plan if m == mode]
            if not items:
                continue
            try:
                info = llm.prepare(mode)
            except ModeUnavailable as exc:
                env.log(f"SKIP mode {mode}: {exc}")
                results.doc["mode_info"][mode] = ModeInfo(
                    mode=mode, toggle="unavailable", skipped=True, notes=[str(exc)]
                ).to_json()
                results.note(f"{mode}: skipped: {exc}")
                index += len(items)
                results.save()
                continue
            results.doc["mode_info"][mode] = info.to_json()
            for text in info.notes:
                results.note(f"{mode}: {text}")
            env.log(
                f"mode {mode}: provider={info.provider} llm={info.llm_status}"
                f"{' (DEGRADED)' if info.degraded else ''}"
            )
            for sc, n in items:
                index += 1
                env.log(f"[{index}/{len(plan)}] {sc.id} {mode} run {n}/{runs}: {sc.title}")
                record = run_once(env, sc, mode, n, info)
                results.add_run(record)
                results.save()
                env.log(_verdict(record))
        status, code = "completed", 0
        return code
    except KeyboardInterrupt:
        env.log("interrupted: restoring the LLM provider and writing partial results")
        results.note("run interrupted before completion; results are partial")
        return code
    finally:
        llm.restore()
        results.finish(status, env.now(), latest)
        if report is not None and results.doc.get("runs"):
            write_report(results.doc, report)
            env.log(f"report: {report}")
        env.log(f"results: {results.path} ({status})")


def _verdict(r: Mapping[str, Any]) -> str:
    def yn(v: Any) -> str:
        return "-" if v is None else ("yes" if v else "no")

    failed = [k for k, v in (r.get("checks") or {}).items() if not v]
    verdict = "PASS" if r.get("passed") else "FAIL"
    acts = [a.get("action_id") for a in r.get("actions") or []]
    return (
        f"{verdict}  {r.get('scenario')} {r.get('mode')}#{r.get('run')} "
        f"{r.get('incident_id') or 'no incident'} {r.get('final_state') or ''} "
        f"top1={yn(r.get('top1'))} category={yn(r.get('category'))} "
        f"mttd={r.get('mttd_s')}s mttr={r.get('mttr_s')}s actions={acts} "
        f"fp={r.get('false_positive_incidents')}"
        f"{' failed=' + ','.join(failed) if failed else ''}"
        f"{' error=' + str(r.get('error')) if r.get('error') else ''}"
    )


def _on_sigterm(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m eval.runner",
        description="Sentinel evaluation harness: inject S1-S9, score RCA/remediation, report.",
    )
    p.add_argument("--runs", type=int, default=1, help="runs per scenario and mode (default 1)")
    p.add_argument("--mode", default="both", help="ai | rules_only | both (default both)")
    p.add_argument(
        "--scenarios", default=None, help="comma-separated ids, e.g. S1,S4 (default all)"
    )
    p.add_argument("--resume", type=Path, default=None, help="results file to continue")
    p.add_argument("--brain", default=os.environ.get("SENTINEL_BRAIN_URL", DEFAULT_BRAIN))
    p.add_argument("--results-dir", type=Path, default=RESULTS_DIR)
    p.add_argument("--scenarios-file", type=Path, default=SCENARIOS_PATH)
    p.add_argument("--report", type=Path, default=REPORT_PATH, help="markdown report to regenerate")
    p.add_argument("--no-report", action="store_true", help="do not regenerate the report")
    args = p.parse_args(argv)
    if args.runs < 1:
        p.error("--runs must be >= 1")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        modes = parse_modes(args.mode)
        scenarios = select(load_scenarios(args.scenarios_file), args.scenarios)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    env = Env(brain=HttpBrain(args.brain))
    config: Json = {
        "runs": args.runs,
        "mode": args.mode,
        "scenarios": [s.id for s in scenarios],
        "settle_s": {s.id: s.settle_s for s in scenarios},
        "reset": "scripts/chaos.sh reset + clean slate (no DB wipe, D-070)",
    }
    results = (
        Results.load(args.resume)
        if args.resume
        else Results.new(args.results_dir, env.now(), config)
    )
    signal.signal(signal.SIGTERM, _on_sigterm)
    env.log(
        f"{results.doc['run_id']}: {len(scenarios)} scenarios x {len(modes)} modes x {args.runs} "
        f"runs -> {results.path}"
    )
    return execute(
        env,
        scenarios,
        modes,
        args.runs,
        results,
        args.results_dir / "latest.json",
        None if args.no_report else args.report,
    )


if __name__ == "__main__":
    sys.exit(main())
