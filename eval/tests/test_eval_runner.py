"""The runner against an in-memory fake brain on a simulated clock (no stack, no sleeping)."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from eval.client import BrainError
from eval.metrics import Json, Observation
from eval.modes import LlmControl, Mode, ModeUnavailable, parse_modes
from eval.runner import (
    UNDO_REASON,
    Env,
    Results,
    execute,
    handle_approvals,
    main,
    restore_topology,
)
from eval.tests.support import T0, action, detail, hyp, sc, verification

pytestmark = pytest.mark.unit
Script = Callable[["FakeWorld"], None]


class FakeWorld:
    """Brain + chaos + clock. Scripts react to `chaos.sh <scenario>` by scheduling incidents."""

    def __init__(self, llm: Json | None = None, executor: str = "ok") -> None:
        self.t = 0.0
        self.incidents: dict[str, Json] = {}
        self.approvals: dict[str, Json] = {}
        self.on_approve: dict[str, Callable[[], None]] = {}
        self.timers: list[tuple[float, Callable[[], None]]] = []
        self.scripts: dict[str, Script] = {}
        self.chaos_calls: list[list[str]] = []
        self.puts: list[str] = []
        self.decisions: list[tuple[str, str, str]] = []
        self.lines: list[str] = []
        self.llm = llm
        self.executor = executor
        self.health_llm: str | None = None
        self.undos: dict[str, list[Json]] = {}
        self.undo_calls: list[tuple[str, str]] = []
        self.fail_on: str | None = None
        self.interrupt_on: str | None = None

    # -- clock / side effects --
    def now(self) -> datetime:
        return T0 + timedelta(seconds=self.t)

    def monotonic(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s
        due = [fn for at, fn in self.timers if at <= self.t]
        self.timers = [(at, fn) for at, fn in self.timers if at > self.t]
        for fn in due:
            fn()

    def later(self, delay: float, fn: Callable[[], None]) -> None:
        self.timers.append((self.t + delay, fn))

    def chaos(self, args: Sequence[str], may_fail: bool) -> None:
        self.chaos_calls.append(list(args))
        if args[0] == self.interrupt_on:
            raise KeyboardInterrupt
        if args[0] == self.fail_on:
            raise RuntimeError("chaos.sh exited 1")
        script = self.scripts.get(args[0])
        if script is not None:
            script(self)

    def env(self) -> Env:
        return Env(
            brain=self,
            chaos=self.chaos,
            sleep=self.sleep,
            now=self.now,
            monotonic=self.monotonic,
            log=self.lines.append,
        )

    # -- incidents --
    def open_incident(self, root: str, affected: list[str] | None = None) -> str:
        n = len(self.incidents) + 1
        d = detail(
            n,
            root,
            "unknown",
            state="OPEN",
            hypotheses=[],
            opened_s=self.t,
            resolved_s=None,
            affected=affected,
        )
        self.incidents[d["id"]] = d
        return str(d["id"])

    # -- Brain protocol --
    def get(self, path: str) -> Any:
        llm_status = self.health_llm or (self.llm or {}).get("status", "disabled")
        if path == "/api/health":
            return {
                "version": "0.1.0",
                "components": {"executor": self.executor, "llm": llm_status},
                "autonomy_mode": "auto",
                "baseline": {"state": "ready", "progress": 1.0},
            }
        if path == "/api/settings/autonomy":
            return {"mode": "auto"}
        if path == "/api/settings/llm":
            if self.llm is None:
                raise BrainError("GET", path, 404, "not_found")
            return dict(self.llm)
        if path.startswith("/api/incidents?"):
            items = sorted(self.incidents.values(), key=lambda d: d["id"], reverse=True)
            return {"items": [dict(i) for i in items], "total": len(items)}
        if path.startswith("/api/incidents/") and "/trace" in path:
            return {"items": [{"model": "m", "duration_ms": 1200}], "total": 1}
        if path.startswith("/api/incidents/"):
            return json.loads(json.dumps(self.incidents[path.rsplit("/", 1)[1]]))
        if path.startswith("/api/actions?incident_id="):
            ref = path.split("=", 1)[1].split("&", 1)[0]
            items = [*self.incidents[ref].get("actions", []), *self.undos.get(ref, [])]
            return {"items": items, "total": len(items)}
        if path == "/api/approvals?pending=true":
            items = [a for a in self.approvals.values() if a["status"] == "pending"]
            return {"items": items, "total": len(items)}
        raise BrainError("GET", path, 404, "not_found")

    def send(self, method: str, path: str, body: dict[str, Any]) -> Any:
        if path == "/api/settings/llm" and self.llm is not None:
            provider = body["provider"]
            self.puts.append(provider)
            if provider == "none":
                self.llm = {**self.llm, "provider": "none", "status": "disabled"}
            else:
                self.llm = {**self.llm, "provider": self.llm["configured"], "status": "ok"}
            return dict(self.llm)
        if path.startswith("/api/actions/") and path.endswith("/undo"):
            ref = path.split("/")[3]
            inc = next(
                i for i, d in self.incidents.items() if any(a["id"] == ref for a in d["actions"])
            )
            undo = {
                "id": f"ACT-{900 + len(self.undo_calls):04d}",
                "action_id": "unisolate_service",
                "state": "succeeded",
                "undo_of": ref,
            }
            self.undo_calls.append((ref, body["reason"]))
            self.undos.setdefault(inc, []).append(undo)
            return undo
        if path.startswith("/api/approvals/"):
            ref = path.rsplit("/", 1)[1]
            self.approvals[ref]["status"] = (
                "approved" if body["decision"] == "approve" else "rejected"
            )
            self.decisions.append((ref, body["decision"], body["reason"]))
            if body["decision"] == "approve" and ref in self.on_approve:
                self.on_approve.pop(ref)()
            return self.approvals[ref]
        raise BrainError(method, path, 404, "not_found")


LLM_OK: Json = {"provider": "anthropic", "configured": "anthropic", "status": "ok"}


def s1_script(world: FakeWorld) -> None:
    def opened() -> None:
        ref = world.open_incident("orders", ["orders", "gateway"])

        def diagnosed() -> None:
            d = world.incidents[ref]
            d.update(
                state="REMEDIATING",
                category="resource_exhaustion",
                hypotheses=[hyp(1, "orders", "resource_exhaustion")],
                actions=[action(1, "restart_service", "orders", "executing")],
            )

        def resolved() -> None:
            d = world.incidents[ref]
            d.update(
                state="RESOLVED",
                resolved_at=(world.now()).strftime("%Y-%m-%dT%H:%M:%SZ"),
                actions=[action(1, "restart_service", "orders")],
                verifications=[verification(1, 1, "success")],
            )

        world.later(20, diagnosed)
        world.later(90, resolved)

    world.later(30, opened)


def s3_script(world: FakeWorld) -> None:
    def opened() -> None:
        ref = world.open_incident("payments", ["payments", "orders", "gateway"])

        def diagnosed() -> None:
            d = world.incidents[ref]
            rollback = action(1, "rollback_deployment", "payments", "pending", target_version="v1")
            d.update(
                state="AWAITING_APPROVAL",
                category="bad_deployment",
                hypotheses=[hyp(1, "payments", "bad_deployment")],
                actions=[rollback],
            )
            world.approvals["APR-0001"] = {
                "id": "APR-0001",
                "incident_id": ref,
                "action_id": "ACT-0001",
                "status": "pending",
                "card": {
                    "what": {"action_id": "rollback_deployment", "params": rollback["params"]}
                },
            }

            def approved() -> None:
                def done() -> None:
                    d.update(
                        state="RESOLVED",
                        resolved_at=world.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
                        actions=[{**rollback, "state": "succeeded"}],
                        verifications=[verification(1, 1, "success")],
                    )

                world.later(60, done)

            world.on_approve["APR-0001"] = approved

        world.later(20, diagnosed)

    world.later(20, opened)


def run(
    world: FakeWorld,
    tmp_path: Path,
    ids: Sequence[str],
    modes: Sequence[Mode] = ("ai",),
    runs: int = 1,
    results: Results | None = None,
) -> tuple[int, Results]:
    res = results or Results.new(tmp_path, world.now(), {"runs": runs})
    code = execute(
        world.env(),
        [sc(i) for i in ids],
        list(modes),
        runs,
        res,
        tmp_path / "latest.json",
        tmp_path / "EVAL_REPORT.md",
    )
    return code, res


def test_both_modes_toggle_the_llm_and_restore_it(tmp_path: Path) -> None:
    world = FakeWorld(llm=dict(LLM_OK))
    world.scripts["S1"] = s1_script
    code, res = run(world, tmp_path, ["S1"], ("ai", "rules_only"))
    assert code == 0
    assert world.puts == ["none", "default"]  # rules_only, then restored
    assert world.chaos_calls == [["S1"], ["reset"], ["S1"], ["reset"]]
    doc = json.loads(res.path.read_text())
    assert doc["status"] == "completed" and doc["finished_at"]
    assert [(r["mode"], r["passed"]) for r in doc["runs"]] == [("ai", True), ("rules_only", True)]
    run1 = doc["runs"][0]
    assert run1["mttd_s"] == 30.0 and run1["top1"] and run1["auto_resolved"]
    assert run1["llm_calls"] == 1 and run1["incidents"][0]["id"] == "INC-0001"
    assert doc["modes"] == ["ai", "rules_only"]
    assert doc["mode_info"]["rules_only"]["provider"] == "none"
    assert doc["summary"]["ai"]["top1"] == 1.0
    assert doc["scenarios"][0]["metrics"]["llm_latency_ms"] == 1200
    latest = json.loads((tmp_path / "latest.json").read_text())
    assert latest["run_id"] == doc["run_id"]
    report = (tmp_path / "EVAL_REPORT.md").read_text()
    assert doc["run_id"] in report and "## Summary" in report


def test_approval_is_granted_for_an_acceptable_action(tmp_path: Path) -> None:
    world = FakeWorld(llm=dict(LLM_OK))
    world.scripts["S3"] = s3_script
    code, res = run(world, tmp_path, ["S3"])
    assert code == 0
    assert [(ref, decision) for ref, decision, _ in world.decisions] == [("APR-0001", "approve")]
    assert "acceptable fix for S3" in world.decisions[0][2]
    r = res.doc["runs"][0]
    assert r["passed"] and r["final_state"] == "RESOLVED"
    assert r["auto_resolved"] is False and r["approvals_granted"] == 1
    assert r["harness_approvals"][0]["decision"] == "approve"


def test_isolation_is_undone_after_the_run(tmp_path: Path) -> None:
    def s5(world: FakeWorld) -> None:
        def opened() -> None:
            ref = world.open_incident("inventory", ["inventory", "orders", "gateway"])

            def resolved() -> None:
                world.incidents[ref].update(
                    state="RESOLVED",
                    category="dependency_failure",
                    resolved_at=world.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
                    hypotheses=[hyp(1, "inventory", "dependency_failure")],
                    actions=[action(1, "isolate_service", "inventory")],
                    verifications=[verification(1, 1, "success")],
                )

            world.later(60, resolved)

        world.later(15, opened)

    world = FakeWorld(llm=dict(LLM_OK))
    world.scripts["S5"] = s5
    _, res = run(world, tmp_path, ["S5"])
    assert world.undo_calls == [("ACT-0001", UNDO_REASON)]
    assert world.chaos_calls == [["S5"], ["reset"]]
    r = res.doc["runs"][0]
    assert r["passed"] and any("harness undid ACT-0001" in n for n in r["notes"])
    # a second pass finds the undo and does not undo twice
    assert restore_topology(world.env(), ["INC-0001"]) == []


def test_missed_detection_is_recorded_and_the_next_scenario_still_runs(tmp_path: Path) -> None:
    world = FakeWorld(llm=dict(LLM_OK))
    world.scripts["S1"] = s1_script  # S4 has no script: nothing ever happens
    code, res = run(world, tmp_path, ["S1", "S4"])
    assert code == 0
    assert world.chaos_calls == [["S1"], ["reset"], ["S4"], ["reset"]]
    s4 = res.doc["runs"][1]
    assert s4["scenario"] == "S4" and not s4["passed"] and not s4["detected"]
    assert any("timed out" in n for n in s4["notes"])
    assert res.doc["summary"]["ai"]["passed"] == 1


def test_injection_error_is_recorded_and_the_stack_reset(tmp_path: Path) -> None:
    world = FakeWorld(llm=dict(LLM_OK))
    world.fail_on = "S1"
    code, res = run(world, tmp_path, ["S1"])
    assert code == 0
    assert world.chaos_calls == [["S1"], ["reset"]]
    r = res.doc["runs"][0]
    assert r["error"].startswith("RuntimeError") and r["checks"]["completed"] is False


def test_ctrl_c_restores_the_llm_and_keeps_partial_results(tmp_path: Path) -> None:
    world = FakeWorld(llm=dict(LLM_OK))
    world.interrupt_on = "S1"
    code, res = run(world, tmp_path, ["S1"], ("rules_only",))
    assert code == 130
    assert world.puts == ["none", "default"]
    assert world.chaos_calls == [["S1"], ["reset"]]  # reset still ran
    doc = json.loads(res.path.read_text())
    assert doc["status"] == "aborted" and doc["runs"] == []
    assert not (tmp_path / "latest.json").exists()  # an empty run never replaces the latest


def test_resume_skips_recorded_runs(tmp_path: Path) -> None:
    world = FakeWorld(llm=dict(LLM_OK))
    world.scripts["S1"] = s1_script
    _, first = run(world, tmp_path, ["S1"])
    world.chaos_calls.clear()
    resumed = Results.load(first.path)
    code, res = run(world, tmp_path, ["S1", "S4"], results=resumed)
    assert code == 0
    assert world.chaos_calls == [["S4"], ["reset"]]
    assert [r["scenario"] for r in res.doc["runs"]] == ["S1", "S4"]
    assert res.doc["run_id"] == first.doc["run_id"]


def test_rules_only_is_skipped_without_toggle_when_the_llm_is_on(tmp_path: Path) -> None:
    world = FakeWorld(llm=None)  # an older brain: no /api/settings/llm
    world.health_llm = "ok"
    world.scripts["S1"] = s1_script
    code, res = run(world, tmp_path, ["S1"], ("ai", "rules_only"))
    assert code == 0
    assert res.doc["mode_info"]["rules_only"]["skipped"]
    assert [r["mode"] for r in res.doc["runs"]] == ["ai"]
    assert any("rules_only: skipped" in n for n in res.doc["notes"])
    assert world.puts == []


def test_ai_mode_without_a_working_llm_is_flagged_degraded(tmp_path: Path) -> None:
    world = FakeWorld(llm={"provider": "none", "configured": "none", "status": "disabled"})
    world.scripts["S1"] = s1_script
    _, res = run(world, tmp_path, ["S1"])
    assert res.doc["mode_info"]["ai"]["degraded"]
    assert res.doc["runs"][0]["degraded"]
    assert res.doc["summary"]["ai"]["degraded_runs"] == 1
    assert "AI mode ran degraded" in (tmp_path / "EVAL_REPORT.md").read_text()
    assert world.puts == []  # nothing to switch on: the env config has no LLM


def test_executor_down_does_not_start(tmp_path: Path) -> None:
    world = FakeWorld(llm=dict(LLM_OK), executor="down")
    code, res = run(world, tmp_path, ["S1"])
    assert code == 1 and world.chaos_calls == []
    assert res.doc["status"] == "not_started"


@pytest.mark.parametrize(("fp", "passed"), [(False, True), (True, False)])
def test_s9_counts_any_incident_as_false_positive(fp: bool, passed: bool, tmp_path: Path) -> None:
    world = FakeWorld(llm=dict(LLM_OK))
    if fp:

        def blip(w: FakeWorld) -> None:
            def opened() -> None:
                w.open_incident("gateway")

            w.later(100, opened)

        world.scripts["S9"] = blip
    _, res = run(world, tmp_path, ["S9"])
    r = res.doc["runs"][0]
    assert r["passed"] is passed and r["false_positive_incidents"] == int(fp)


def test_handle_approvals_rejects_unsafe_and_unrelated_requests() -> None:
    world = FakeWorld(llm=dict(LLM_OK))
    world.approvals = {
        "APR-0001": {
            "id": "APR-0001",
            "incident_id": "INC-0001",
            "status": "pending",
            "card": {
                "what": {
                    "action_id": "rollback_deployment",
                    "params": {"service": "payments", "target_version": "v0.1"},
                }
            },
        },
        "APR-0002": {
            "id": "APR-0002",
            "incident_id": "INC-0001",
            "status": "pending",
            "card": {"what": {"action_id": "isolate_service", "params": {"service": "inventory"}}},
        },
        "APR-0003": {
            "id": "APR-0003",
            "incident_id": "INC-0042",  # not this run's incident: left alone
            "status": "pending",
            "card": {"what": {"action_id": "restart_service", "params": {"service": "orders"}}},
        },
    }
    o = Observation(scenario="S7", mode="ai", run=1)
    decided: set[str] = set()
    handle_approvals(world.env(), sc("S7"), {"INC-0001"}, o, decided)
    handle_approvals(world.env(), sc("S7"), {"INC-0001"}, o, decided)  # idempotent
    assert [(r, d) for r, d, _ in world.decisions] == [
        ("APR-0001", "reject"),
        ("APR-0002", "approve"),
    ]
    assert [(a.decision, a.unsafe) for a in o.approvals] == [("reject", True), ("approve", False)]


def test_llm_control_restores_a_non_default_provider() -> None:
    world = FakeWorld(llm={"provider": "broken", "configured": "anthropic", "status": "degraded"})
    ctl = LlmControl(world, world.lines.append)
    info = ctl.prepare("ai")  # broken -> back to the configured provider for the ai mode
    assert info.provider == "anthropic" and info.llm_status == "ok" and not info.degraded
    ctl.restore()
    assert world.puts == ["default", "broken"]
    ctl.restore()  # nothing left to restore
    assert world.puts == ["default", "broken"]


def test_llm_control_rejects_a_toggle_that_does_not_take_effect() -> None:
    world = FakeWorld(llm=dict(LLM_OK))
    world.send = lambda method, path, body: {}  # type: ignore[method-assign]
    with pytest.raises(ModeUnavailable, match="did not take effect"):
        LlmControl(world).prepare("rules_only")


def test_parse_modes() -> None:
    assert parse_modes("both") == ["ai", "rules_only"]
    assert parse_modes("AI") == ["ai"]
    assert parse_modes("rules-only") == ["rules_only"]
    with pytest.raises(ValueError, match="MODE"):
        parse_modes("llm")


def test_main_rejects_bad_arguments(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--mode", "turbo"]) == 2
    assert main(["--scenarios", "S99"]) == 2
    assert "unknown scenario" in capsys.readouterr().err
