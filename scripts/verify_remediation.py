"""Phase 5 acceptance (BUILD_PLAN Phase 5) on the live stack:

  R1 restart  orders crashes -> incident -> RCA crash -> policy T1 auto -> signed ticket ->
              executor restarts orders -> action succeeded, orders running, incident
              VERIFYING or RESOLVED
  R2 rollback payments v2 (bad deploy) -> RCA bad_deployment -> rollback_deployment to v1 needs
              approval (T2): nothing changes while pending; approve -> executor recreates
              payments on shoplite:v1 -> action succeeded
  R3 audit    GET /api/audit/verify -> intact

Usage: `make verify-remediation` (or `.venv/bin/python scripts/verify_remediation.py R1 R3`).
Faults are reset after each scenario. Needs a rebuilt brain + executor (`make up`).
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.request
from typing import Any

import _auth

BRAIN = "http://127.0.0.1:8000"
TERMINAL = {"RESOLVED", "ESCALATED", "FAILED"}
CLEAN_SLATE_TIMEOUT_S = 420
SETTLE_S = 90  # quiet period after a reset before the next scenario
DETECT_TIMEOUT_S = 180
PLAN_TIMEOUT_S = 180
EXEC_TIMEOUT_S = 240
HOLD_S = 20  # R2: the approval must hold the action this long without anything changing


def get(path: str) -> Any:
    return _auth.get_json(BRAIN, path)


def post(path: str, body: dict[str, Any]) -> Any:
    req = urllib.request.Request(
        BRAIN + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **_auth.headers(BRAIN)},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def sh(*args: str, timeout: float = 180) -> str:
    out = subprocess.run(list(args), check=True, capture_output=True, text=True, timeout=timeout)
    return out.stdout.strip()


def chaos(*args: str, check: bool = True) -> None:
    subprocess.run(["./scripts/chaos.sh", *args], check=check, capture_output=True, timeout=180)


def reset() -> None:
    """Clear faults; retried once (a container Sentinel is restarting can fail compose --wait)."""
    try:
        chaos("reset")
    except subprocess.SubprocessError:
        time.sleep(20)
        chaos("reset")


def compose_ps(service: str, fmt: str) -> str:
    return sh("docker", "compose", "ps", "-a", "--format", fmt, service)


def incidents() -> list[dict[str, Any]]:
    return list(get("/api/incidents?sort=opened_at&limit=200")["items"])


def num(ref: str) -> int:
    return int(ref.split("-")[1])


def wait(what: str, timeout_s: float, probe: Any, every_s: float = 5) -> Any:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(every_s)
    raise TimeoutError(f"timed out after {timeout_s:.0f} s waiting for {what}")


def wait_clean_slate(settle_s: float = SETTLE_S) -> None:
    """No active incident, held for `settle_s`: a reset (container recreate) can itself cause a
    short blip that opens an incident a few tens of seconds later; it must surface and close
    before the next scenario starts, or it would absorb that scenario's anomalies."""
    quiet_since: list[float] = []

    def clean() -> bool:
        active = [i for i in incidents() if i["state"] not in TERMINAL]
        if active:
            names = ", ".join(f"{i['id']} {i['state']}" for i in active)
            print(f"  waiting for active incidents to close: {names}", flush=True)
            quiet_since.clear()
            return False
        if not quiet_since:
            quiet_since.append(time.monotonic())
        return time.monotonic() - quiet_since[0] >= settle_s

    wait("a clean slate", CLEAN_SLATE_TIMEOUT_S + settle_s, clean, every_s=10)


def new_incident(after: int, root: str) -> dict[str, Any]:
    def probe() -> dict[str, Any] | None:
        for i in incidents():
            if num(i["id"]) > after and (
                i.get("root_service") == root or root in i.get("affected_services", [])
            ):
                return i
        return None

    return dict(wait(f"an incident on {root}", DETECT_TIMEOUT_S, probe))


def actions(incident: str) -> list[dict[str, Any]]:
    return list(get(f"/api/actions?incident_id={incident}")["items"])


def r1_restart() -> tuple[bool, str]:
    wait_clean_slate()
    last = max((num(i["id"]) for i in incidents()), default=0)
    t0 = time.monotonic()
    chaos("fault", "orders", "crash", check=False)  # exec dies with the container (exit 137)
    inc = new_incident(last, "orders")
    ref = inc["id"]
    print(f"  {ref} opened after {time.monotonic() - t0:.0f}s ({inc['state']})", flush=True)
    done = wait(
        "restart_service to finish",
        PLAN_TIMEOUT_S + EXEC_TIMEOUT_S,
        lambda: [a for a in actions(ref) if a["state"] in ("succeeded", "failed", "denied")],
    )
    act = done[0]
    detail = get(f"/api/incidents/{ref}")
    state = compose_ps("orders", "{{.State}}")
    ok = (
        act["action_id"] == "restart_service"
        and act["params"].get("service") == "orders"
        and act["state"] == "succeeded"
        and act["risk_tier"] == "T1"
        and state == "running"
        and detail["state"] in ("VERIFYING", "RESOLVED")
    )
    return ok, (
        f"{ref} rca={detail.get('category')} action={act['id']} {act['action_id']} "
        f"{act['params']} tier={act['risk_tier']} state={act['state']} ticket={act['ticket_id']} "
        f"orders={state} incident={detail['state']} total={time.monotonic() - t0:.0f}s"
    )


def r2_rollback() -> tuple[bool, str]:
    wait_clean_slate()
    last = max((num(i["id"]) for i in incidents()), default=0)
    t0 = time.monotonic()
    chaos("S3")
    inc = new_incident(last, "payments")
    ref = inc["id"]
    print(f"  {ref} opened after {time.monotonic() - t0:.0f}s", flush=True)

    def pending() -> list[dict[str, Any]]:
        items = get("/api/approvals?pending=true")["items"]
        return [a for a in items if a["incident_id"] == ref]

    approval = wait("an approval request", PLAN_TIMEOUT_S, pending)[0]
    what = approval["card"]["what"]
    print(f"  {approval['id']} pending: {what} tier={approval['card']['risk_tier']}", flush=True)
    time.sleep(HOLD_S)
    held_image = compose_ps("payments", "{{.Image}}")
    held_action = next(a for a in actions(ref) if a["id"] == approval["action_id"])
    held = held_image == "shoplite:v2" and held_action["state"] == "pending"
    print(f"  after {HOLD_S}s: payments={held_image} action={held_action['state']}", flush=True)
    post(
        f"/api/approvals/{approval['id']}",
        {"decision": "approve", "reason": "deploy timing matches the 500s (verify script)"},
    )
    act = wait(
        "the rollback to finish",
        EXEC_TIMEOUT_S,
        lambda: [
            a
            for a in actions(ref)
            if a["id"] == approval["action_id"] and a["state"] in ("succeeded", "failed")
        ],
    )[0]
    image = compose_ps("payments", "{{.Image}}")
    detail = get(f"/api/incidents/{ref}")
    ok = (
        held
        and what
        == {
            "action_id": "rollback_deployment",
            "params": {"service": "payments", "target_version": "v1"},
        }
        and act["state"] == "succeeded"
        and image == "shoplite:v1"
    )
    return ok, (
        f"{ref} rca={detail.get('category')} {approval['id']} {what['action_id']} -> "
        f"{what['params']} held={held} action={act['state']} payments={image} "
        f"incident={detail['state']} total={time.monotonic() - t0:.0f}s"
    )


def r3_audit() -> tuple[bool, str]:
    v = get("/api/audit/verify")
    page = get("/api/audit?limit=500")
    events = sorted({e["event"] for e in page["items"]})
    return bool(v["intact"]) and v["entries"] > 0, (
        f"intact={v['intact']} entries={v['entries']} first_bad_seq={v['first_bad_seq']} "
        f"events={','.join(events)}"
    )


SCENARIOS = {"R1": r1_restart, "R2": r2_rollback, "R3": r3_audit}


def main(argv: list[str]) -> int:
    names = argv or list(SCENARIOS)
    health = get("/api/health")
    comps = health.get("components", {})
    print(
        f"executor={comps.get('executor')} llm={comps.get('llm')} "
        f"autonomy={health.get('autonomy_mode')} baseline={health.get('baseline', {}).get('state')}"
    )
    if comps.get("executor") != "ok":
        print("FAIL  executor is not ok")
        return 1

    def baseline_ready() -> bool:
        b = get("/api/health").get("baseline", {})
        if b.get("state") != "ready":
            print(f"  baseline learning ({b.get('progress', 0):.0%}) ...", flush=True)
        return bool(b.get("state") == "ready")

    wait("the brain baseline", 300, baseline_ready, every_s=15)
    passed = 0
    for name in names:
        try:
            ok, detail = SCENARIOS[name]()
        except Exception as exc:  # report and continue with the next scenario
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        finally:
            if name != "R3":
                try:
                    reset()
                except subprocess.SubprocessError as exc:
                    print(f"  reset failed: {exc}")
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)
    print(f"{passed}/{len(names)} passed")
    return 0 if passed == len(names) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
