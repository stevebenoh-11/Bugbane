"""Phase 11 acceptance (BUILD_PLAN Phase 11, self-resilience) on the live stack:

  K1 kill-brain  S4 (inventory crash) -> wait until the incident is REMEDIATING (action executing)
                 or VERIFYING -> kill sentinel-brain -> it comes back (restart policy) -> the
                 incident still resolves, the brain audits `brain.resumed`, and nothing ran twice:
                 one ledger row and at most one executor run per idempotency key (D-007, D-076)
  K2 degraded    PUT /api/settings/llm {"provider": "broken"} -> health llm=down, degraded_mode ->
                 S4 still RESOLVED on the deterministic fallback (degraded_mode, 0 tokens) ->
                 PUT {"provider": "default"} restores the configured provider
  K3 health      GET /api/health reports every component; every Sentinel container has a restart
                 policy and a healthcheck and is healthy

Kill modes (K1, `--kill=auto|crash|docker`):
  crash   SIGKILL the uvicorn process inside the container (needs `init: true` on sentinel-brain,
          so uvicorn is not PID 1): a real crash, the restart policy brings it back.
  docker  `docker kill sentinel-brain`. Docker cancels the restart policy for a container killed
          through the API, so after 20 s without a restart the script runs `docker start` (as an
          orchestrator would) and says so.
  auto    crash when the container has an init process, else docker (default).

Usage: `make verify-resilience` (or `.venv/bin/python scripts/verify_resilience.py K3 K1`).
On the cloud VM (brain port not published): `SENTINEL_URL=https://<domain> ...` - run it on the VM,
K1 and K3 use the local Docker CLI.
Faults are reset after K1 and K2. Never run chaos/reset by hand while this runs.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import UTC, datetime
from typing import Any

import _auth
import verify_remediation as vr

BRAIN_CONTAINER = "sentinel-brain"
SENTINEL_CONTAINERS = (
    "sentinel-brain",
    "sentinel-executor",
    "sentinel-db",
    "sentinel-prometheus",
    "sentinel-socket-proxy",
    "sentinel-dashboard",
)
OPTIONAL_CONTAINERS = ("sentinel-caddy",)  # cloud override only
COMPONENTS = ("brain", "db", "executor", "prometheus", "collectors", "llm")
COMPONENT_STATES = {"ok", "degraded", "down", "disabled", "unknown"}
MID_FLIGHT = {"REMEDIATING", "VERIFYING"}
KILL_WINDOW_S = 420  # detection + RCA + planning of S4
RESTART_POLICY_WAIT_S = 20
BRAIN_UP_TIMEOUT_S = 180
RESOLVE_TIMEOUT_S = 600

# Kill uvicorn (not PID 1 when the container runs an init) with SIGKILL: a crash, not a stop.
CRASH_SNIPPET = """
import os, signal
for p in os.listdir('/proc'):
    if not p.isdigit() or int(p) in (1, os.getpid()):
        continue
    try:
        cmd = open(f'/proc/{p}/cmdline', 'rb').read()
    except OSError:
        continue
    if b'uvicorn' in cmd:
        os.kill(int(p), signal.SIGKILL)
        print(p)
"""

kill_mode = "auto"


def put(path: str, body: dict[str, Any]) -> Any:
    req = urllib.request.Request(
        vr.BRAIN + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **_auth.headers(vr.BRAIN)},
        method="PUT",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def inspect(container: str, fmt: str) -> str:
    try:
        return vr.sh("docker", "inspect", "-f", fmt, container, timeout=30)
    except subprocess.CalledProcessError:
        return ""


def iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def brain_up() -> bool:
    try:
        health = _auth.get_json(vr.BRAIN, "/api/health", timeout=5)
    except (urllib.error.URLError, OSError, ValueError):
        return False
    return bool(health.get("components", {}).get("db") == "ok")


def kill_brain() -> str:
    """Kill the brain; return how it was brought back (for the report)."""
    has_init = inspect(BRAIN_CONTAINER, "{{.HostConfig.Init}}") == "true"
    mode = kill_mode if kill_mode != "auto" else ("crash" if has_init else "docker")
    if mode == "crash":
        if not has_init:
            raise RuntimeError("--kill=crash needs `init: true` on sentinel-brain")
        pid = vr.sh("docker", "exec", BRAIN_CONTAINER, "python", "-c", CRASH_SNIPPET, timeout=30)
        print(f"  SIGKILL uvicorn (pid {pid or '?'}) inside {BRAIN_CONTAINER}", flush=True)
    else:
        vr.sh("docker", "kill", BRAIN_CONTAINER, timeout=30)
        print(f"  docker kill {BRAIN_CONTAINER}", flush=True)
    deadline = time.monotonic() + RESTART_POLICY_WAIT_S
    time.sleep(2)
    while time.monotonic() < deadline:
        if inspect(BRAIN_CONTAINER, "{{.State.Running}}") == "true":
            return f"{mode}: restarted by the restart policy"
        time.sleep(1)
    vr.sh("docker", "start", BRAIN_CONTAINER, timeout=60)
    return f"{mode}: no restart by Docker in {RESTART_POLICY_WAIT_S}s; `docker start` by the script"


def executor_runs(since: str) -> Counter[str]:
    """Executions per idempotency key in the executor's structured log since `since` (a run is a
    `succeeded`/`failed` outcome; `duplicate:*` replays and refusals do not count)."""
    out = subprocess.run(
        ["docker", "logs", "--since", since, "sentinel-executor"],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    runs: Counter[str] = Counter()
    for line in (out.stdout + out.stderr).splitlines():
        start = line.find('{"event"')
        if start < 0:
            continue
        try:
            rec = json.loads(line[start:])
        except ValueError:
            continue
        if rec.get("endpoint") == "execute" and rec.get("status") in ("succeeded", "failed"):
            runs[str(rec.get("idempotency_key"))] += 1
    return runs


def audit_events(after_seq: int = 0) -> list[dict[str, Any]]:
    page = vr.get(f"/api/audit?limit=500&after_seq={after_seq}")
    return list(page["items"])


def audit_seq() -> int:
    page = vr.get("/api/audit?limit=1")
    return int(page.get("total") or 0)


def k1_kill_brain() -> tuple[bool, str]:
    vr.wait_clean_slate()
    last = max((vr.num(i["id"]) for i in vr.incidents()), default=0)
    seq0 = audit_seq()
    since = iso_now()
    t0 = time.monotonic()
    vr.chaos("S4")
    inc = vr.new_incident(last, "inventory")
    ref = inc["id"]
    print(f"  {ref} opened after {time.monotonic() - t0:.0f}s", flush=True)

    def mid_flight() -> tuple[str, list[dict[str, Any]]] | None:
        d = vr.get(f"/api/incidents/{ref}")
        acts = vr.actions(ref)
        executing = any(a["state"] == "executing" for a in acts)
        if executing or d["state"] in MID_FLIGHT:
            return str(d["state"]), acts
        if d["state"] in vr.TERMINAL:
            raise RuntimeError(f"{ref} reached {d['state']} before the kill window")
        return None

    state, acts = vr.wait("REMEDIATING/VERIFYING", KILL_WINDOW_S, mid_flight, every_s=0.5)
    at_kill = ", ".join(f"{a['id']} {a['action_id']}:{a['state']}" for a in acts) or "no action"
    print(f"  killing the brain: {ref} {state}; {at_kill}", flush=True)
    t_kill = time.monotonic()
    how = kill_brain()
    vr.wait("the brain to answer /api/health", BRAIN_UP_TIMEOUT_S, brain_up, every_s=2)
    downtime = time.monotonic() - t_kill
    restarts = inspect(BRAIN_CONTAINER, "{{.RestartCount}}")
    print(f"  brain back after {downtime:.0f}s ({how}; RestartCount={restarts})", flush=True)

    final = vr.wait(
        f"{ref} to finish",
        RESOLVE_TIMEOUT_S,
        lambda: d if (d := vr.get(f"/api/incidents/{ref}"))["state"] in vr.TERMINAL else None,
        every_s=10,
    )
    acts = vr.actions(ref)
    keys = Counter(a["idempotency_key"] for a in acts)
    dup_rows = {k: n for k, n in keys.items() if n > 1}
    runs = executor_runs(since)
    twice = {k: n for k, n in runs.items() if n > 1 and k in keys}
    events = audit_events(seq0)
    resumed = [e for e in events if e["event"] == "brain.resumed"]
    executed = Counter(
        e["payload"].get("idempotency_key") for e in events if e["event"] == "action.executed"
    )
    audited_twice = {k: n for k, n in executed.items() if n > 1 and k in keys}
    replayed = [a["id"] for a in acts if (a.get("result") or {}).get("duplicate")]
    ok = (
        final["state"] == "RESOLVED"
        and bool(acts)
        and all(a["state"] in ("succeeded", "undone") for a in acts)
        and not dup_rows
        and not twice
        and not audited_twice
        and bool(resumed)
    )
    return ok, (
        f"{ref} killed at {state} ({at_kill}); {how}; down {downtime:.0f}s; "
        f"incident={final['state']} actions="
        f"{[(a['id'], a['action_id'], a['state']) for a in acts]} replayed={replayed} "
        f"executor_runs={dict(runs)} duplicate_rows={dup_rows} run_twice={twice} "
        f"audited_twice={audited_twice} brain.resumed={len(resumed)} "
        f"total={time.monotonic() - t0:.0f}s"
    )


def k2_degraded() -> tuple[bool, str]:
    vr.wait_clean_slate()
    before = vr.get("/api/settings/llm")
    try:
        switched = put("/api/settings/llm", {"provider": "broken"})
        health = vr.get("/api/health")
        llm = health.get("components", {}).get("llm")
        flagged = switched["status"] == "down" and llm == "down" and health["degraded_mode"]
        print(
            f"  LLM broken: setting={switched} health llm={llm} degraded_mode="
            f"{health['degraded_mode']}",
            flush=True,
        )
        last = max((vr.num(i["id"]) for i in vr.incidents()), default=0)
        t0 = time.monotonic()
        vr.chaos("S4")
        ref = vr.new_incident(last, "inventory")["id"]
        print(f"  {ref} opened after {time.monotonic() - t0:.0f}s", flush=True)
        final = vr.wait(
            f"{ref} to finish",
            RESOLVE_TIMEOUT_S,
            lambda: d if (d := vr.get(f"/api/incidents/{ref}"))["state"] in vr.TERMINAL else None,
            every_s=10,
        )
        trace = vr.get(f"/api/incidents/{ref}/trace?limit=200")
        steps = [t.get("step") for t in trace.get("items", [])]
    finally:
        restored = put("/api/settings/llm", {"provider": "default"})
        print(f"  LLM restored: {restored}", flush=True)
    ok = (
        flagged
        and final["state"] == "RESOLVED"
        and bool(final.get("degraded_mode"))
        and "fallback" in steps
        and not final.get("tokens_used")
        and restored["provider"] == before["provider"]
    )
    return ok, (
        f"{ref} {final['state']} category={final.get('category')} "
        f"degraded_mode={final.get('degraded_mode')} tokens={final.get('tokens_used')} "
        f"fallback_step={'fallback' in steps} llm_before={before['provider']} "
        f"restored={restored['provider']}/{restored['status']} total={time.monotonic() - t0:.0f}s"
    )


def k3_health() -> tuple[bool, str]:
    health = vr.get("/api/health")
    comps: dict[str, str] = health.get("components", {})
    missing = [c for c in COMPONENTS if c not in comps]
    bad_values = {k: v for k, v in comps.items() if v not in COMPONENT_STATES}
    problems: list[str] = []
    seen: list[str] = []
    for name in (*SENTINEL_CONTAINERS, *OPTIONAL_CONTAINERS):
        policy = inspect(name, "{{.HostConfig.RestartPolicy.Name}}")
        if not policy:
            if name not in OPTIONAL_CONTAINERS:
                problems.append(f"{name}: not found")
            continue
        has_check = inspect(name, "{{if .Config.Healthcheck}}yes{{end}}") == "yes"
        status = inspect(name, "{{if .State.Health}}{{.State.Health.Status}}{{end}}")
        seen.append(f"{name}={policy}/{status or 'no-healthcheck'}")
        if policy in ("", "no"):
            problems.append(f"{name}: no restart policy")
        if not has_check:
            problems.append(f"{name}: no healthcheck")
        elif status != "healthy":
            problems.append(f"{name}: {status}")
    ok = health.get("status") in ("ok", "degraded") and not missing and not bad_values
    ok = ok and not problems
    return ok, (
        f"status={health.get('status')} components={comps} degraded_mode="
        f"{health.get('degraded_mode')} missing={missing} containers={seen} problems={problems}"
    )


SCENARIOS = {"K1": k1_kill_brain, "K2": k2_degraded, "K3": k3_health}


def main(argv: list[str]) -> int:
    global kill_mode
    # Cloud VM: the brain port is not published; go through Caddy -> dashboard nginx -> brain.
    vr.BRAIN = os.environ.get("SENTINEL_URL", vr.BRAIN).rstrip("/")
    names: list[str] = []
    for arg in argv:
        if arg.startswith("--kill="):
            kill_mode = arg.split("=", 1)[1]
            if kill_mode not in ("auto", "crash", "docker"):
                print("usage: verify_resilience.py [K1 K2 K3] [--kill=auto|crash|docker]")
                return 2
        else:
            names.append(arg.upper())
    names = names or list(SCENARIOS)
    health = vr.get("/api/health")
    comps = health.get("components", {})
    print(
        f"executor={comps.get('executor')} llm={comps.get('llm')} "
        f"autonomy={health.get('autonomy_mode')} baseline={health.get('baseline', {}).get('state')}"
    )
    if any(n in ("K1", "K2") for n in names):
        if comps.get("executor") != "ok":
            print("FAIL  executor is not ok")
            return 1
        if health.get("autonomy_mode") != "auto":
            print("FAIL  autonomy mode must be auto (S4's restart is a T1 automatic action)")
            return 1

    def baseline_ready() -> bool:
        b = vr.get("/api/health").get("baseline", {})
        if b.get("state") != "ready":
            print(f"  baseline learning ({b.get('progress', 0):.0%}) ...", flush=True)
        return bool(b.get("state") == "ready")

    vr.wait("the brain baseline", 300, baseline_ready, every_s=15)
    passed = 0
    for name in names:
        try:
            ok, info = SCENARIOS[name]()
        except Exception as exc:  # report and continue with the next scenario
            ok, info = False, f"{type(exc).__name__}: {exc}"
        finally:
            if name in ("K1", "K2"):
                try:
                    vr.reset()
                except Exception as exc:
                    print(f"  reset failed: {exc}")
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {info}", flush=True)
    print(f"{passed}/{len(names)} passed")
    return 0 if passed == len(names) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
