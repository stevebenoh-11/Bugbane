"""Phase 3 acceptance (BUILD_PLAN Phase 3):

1. S9 (diurnal traffic) for 3 min  -> 0 new incidents.
2. S5 (inventory latency 800 ms)   -> exactly 1 new incident, root candidate `inventory`.

Run with the stack up, loadgen on baseline and the brain's baseline ready: `make verify-incidents`.
Faults and the load profile are always reset at the end. Takes about 7 minutes.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.request
from typing import Any

BRAIN = "http://127.0.0.1:8000"
S9_SECONDS = 180
S5_DETECT_TIMEOUT_S = 90
S5_SETTLE_S = 60


def get(path: str) -> Any:
    with urllib.request.urlopen(BRAIN + path, timeout=10) as resp:
        return json.load(resp)


def chaos(*args: str) -> None:
    subprocess.run(["./scripts/chaos.sh", *args], check=True, capture_output=True, timeout=60)


def incidents_after(last_id: int) -> list[dict[str, Any]]:
    items = get("/api/incidents?sort=opened_at&limit=500")["items"]
    return [i for i in items if int(i["id"].split("-")[1]) > last_id]


def max_incident_id() -> int:
    items = get("/api/incidents?sort=opened_at&limit=1")["items"]
    return int(items[0]["id"].split("-")[1]) if items else 0


def warning_anomalies_since(last_anomaly_id: int) -> list[dict[str, Any]]:
    items = get("/api/anomalies?limit=500")["items"]
    return [
        a for a in items if int(a["id"].split("-")[1]) > last_anomaly_id and a["severity"] != "info"
    ]


def max_anomaly_id() -> int:
    items = get("/api/anomalies?limit=1")["items"]
    return int(items[0]["id"].split("-")[1]) if items else 0


def wait_baseline_ready(timeout_s: float = 300) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        baseline = get("/api/health").get("baseline", {})
        if baseline.get("state") == "ready":
            return
        print(f"  baseline learning ({baseline.get('progress', 0):.0%}) ...", flush=True)
        time.sleep(15)
    raise TimeoutError("brain baseline not ready")


def s9() -> tuple[bool, str]:
    last_inc, last_an = max_incident_id(), max_anomaly_id()
    chaos("S9")
    try:
        for elapsed in range(0, S9_SECONDS, 30):
            print(f"  S9 diurnal {elapsed}s/{S9_SECONDS}s ...", flush=True)
            time.sleep(30)
    finally:
        chaos("reset")
    new = incidents_after(last_inc)
    noisy = warning_anomalies_since(last_an)
    detail = f"{len(new)} incidents, {len(noisy)} anomalies >= warning"
    if noisy:
        detail += ": " + "; ".join(f"{a['service']} {a['signal']} {a['detector']}" for a in noisy)
    return not new, detail


def s5() -> tuple[bool, str]:
    time.sleep(30)  # let the S9 reset settle back to baseline traffic
    last_inc = max_incident_id()
    started = time.monotonic()
    chaos("S5")
    try:
        first_seen: float | None = None
        while time.monotonic() - started < S5_DETECT_TIMEOUT_S:
            if incidents_after(last_inc):
                first_seen = time.monotonic() - started
                break
            time.sleep(3)
        if first_seen is None:
            return False, f"no incident within {S5_DETECT_TIMEOUT_S}s"
        print(
            f"  S5 incident after {first_seen:.0f}s; watching {S5_SETTLE_S}s more ...", flush=True
        )
        time.sleep(S5_SETTLE_S)
    finally:
        chaos("reset")
    new = incidents_after(last_inc)
    if len(new) != 1:
        return False, f"{len(new)} incidents: " + "; ".join(f"{i['id']} {i['title']}" for i in new)
    inc = new[0]
    detail = get(f"/api/incidents/{inc['id']}")
    root = inc["root_service"]
    ok = root == "inventory"
    return ok, (
        f"1 incident {inc['id']} after {first_seen:.0f}s: '{inc['title']}' root={root} "
        f"category={inc['category']} priority={inc['priority_score']} "
        f"affected={inc['affected_services']} anomalies={len(detail['anomalies'])}"
    )


def main() -> int:
    print("waiting for the brain baseline ...", flush=True)
    wait_baseline_ready()
    results = []
    for name, fn in (("S9 no incident", s9), ("S5 one incident", s5)):
        try:
            ok, detail = fn()
        except Exception as exc:  # report, then still run the next scenario
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}  {name:<16} {detail}", flush=True)
    print(f"\n{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
