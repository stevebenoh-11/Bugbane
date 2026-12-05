"""Phase 4 acceptance (BUILD_PLAN Phase 4): RCA names the right root service and category.

For each scenario (default S5, S3, S1): wait for a clean slate (no active incident), inject the
fault, wait for the incident and its RCA, then check the top hypothesis against the expectation and
check `degraded_mode` against the LLM state reported by /api/health:

  llm `ok`                 -> LLM RCA expected        (degraded_mode false)
  llm `disabled`/`degraded` -> deterministic fallback (degraded_mode true, "degraded banner")

Usage: `make verify-rca` (or `.venv/bin/python scripts/verify_rca.py S5 S3`).
Faults are always reset after each scenario. Takes ~4 min per scenario (S1 up to ~9 min).
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.request
from typing import Any

BRAIN = "http://127.0.0.1:8000"
EXPECT: dict[str, tuple[str, str]] = {
    "S1": ("orders", "resource_exhaustion"),
    "S3": ("payments", "bad_deployment"),
    "S5": ("inventory", "dependency_failure"),
}
DETECT_TIMEOUT_S = {"S1": 540, "S3": 180, "S5": 120}
RCA_TIMEOUT_S = 240
CLEAN_SLATE_TIMEOUT_S = 420
TERMINAL = {"RESOLVED", "ESCALATED", "FAILED"}


def get(path: str) -> Any:
    with urllib.request.urlopen(BRAIN + path, timeout=10) as resp:
        return json.load(resp)


def chaos(*args: str) -> None:
    subprocess.run(["./scripts/chaos.sh", *args], check=True, capture_output=True, timeout=120)


def incidents(limit: int = 200) -> list[dict[str, Any]]:
    return list(get(f"/api/incidents?sort=opened_at&limit={limit}")["items"])


def num(ref: str) -> int:
    return int(ref.split("-")[1])


def wait_baseline_ready(timeout_s: float = 300) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        baseline = get("/api/health").get("baseline", {})
        if baseline.get("state") == "ready":
            return
        print(f"  baseline learning ({baseline.get('progress', 0):.0%}) ...", flush=True)
        time.sleep(15)
    raise TimeoutError("brain baseline not ready")


def wait_clean_slate() -> None:
    """Earlier incidents must be closed, or new anomalies would join them (120 s / 2 hops)."""
    deadline = time.monotonic() + CLEAN_SLATE_TIMEOUT_S
    while time.monotonic() < deadline:
        active = [i for i in incidents() if i["state"] not in TERMINAL]
        if not active:
            return
        names = ", ".join(f"{i['id']} {i['state']}" for i in active)
        print(f"  waiting for active incidents to resolve: {names}", flush=True)
        time.sleep(20)
    raise TimeoutError("active incidents did not resolve")


def run(scenario: str, expect_degraded: bool) -> tuple[bool, str]:
    want_root, want_category = EXPECT[scenario]
    wait_clean_slate()
    last = max((num(i["id"]) for i in incidents()), default=0)
    started = time.monotonic()
    chaos(scenario)
    try:
        inc: dict[str, Any] | None = None
        while time.monotonic() - started < DETECT_TIMEOUT_S[scenario]:
            new = [i for i in incidents() if num(i["id"]) > last]
            if new:
                inc = new[-1]  # the first one opened (list is newest first)
                break
            time.sleep(5)
        if inc is None:
            return False, f"no incident within {DETECT_TIMEOUT_S[scenario]}s"
        detected = time.monotonic() - started
        print(
            f"  {scenario}: {inc['id']} opened after {detected:.0f}s; waiting for RCA", flush=True
        )
        detail: dict[str, Any] = {}
        while time.monotonic() - started < detected + RCA_TIMEOUT_S:
            detail = get(f"/api/incidents/{inc['id']}")
            if detail.get("rca_status") and detail.get("hypotheses"):
                break
            time.sleep(5)
        else:
            return (
                False,
                f"{inc['id']}: no RCA within {RCA_TIMEOUT_S}s (state {detail.get('state')})",
            )
        rca_s = time.monotonic() - started - detected
    finally:
        chaos("reset")
    top = detail["hypotheses"][0]
    trace = get(f"/api/incidents/{inc['id']}/trace?limit=200")
    claims = top.get("claims", [])
    verified = sum(1 for c in claims if c.get("verified"))
    ok_root = top["root_service"] == want_root
    ok_cat = top["category"] == want_category
    ok_degraded = bool(detail["degraded_mode"]) == expect_degraded
    ok = ok_root and ok_cat and ok_degraded and detail["rca_status"] == "CONCLUSIVE"
    return ok, (
        f"{inc['id']} root={top['root_service']}{'' if ok_root else f' (want {want_root})'} "
        f"category={top['category']}{'' if ok_cat else f' (want {want_category})'} "
        f"rca={detail['rca_status']} confidence={top['final_confidence']:.2f} "
        f"grounding={top['grounding_score']:.2f} claims={verified}/{len(claims)} verified "
        f"degraded={detail['degraded_mode']}{'' if ok_degraded else ' (unexpected)'} "
        f"evidence={len(detail['evidence'])} trace={trace['total']} "
        f"tokens={detail['tokens_used']} cost=${detail['llm_cost_usd']:.4f} "
        f"detect={detected:.0f}s rca={rca_s:.0f}s"
    )


def main(argv: list[str]) -> int:
    scenarios = [s.upper() for s in argv] or ["S5", "S3", "S1"]
    unknown = [s for s in scenarios if s not in EXPECT]
    if unknown:
        print(f"unknown scenarios {unknown}; choose from {sorted(EXPECT)}")
        return 2
    health = get("/api/health")
    llm = health.get("components", {}).get("llm", "unknown")
    expect_degraded = llm != "ok"
    print(f"LLM component: {llm} -> expecting degraded_mode={expect_degraded}", flush=True)
    print("waiting for the brain baseline ...", flush=True)
    wait_baseline_ready()
    results = []
    for scenario in scenarios:
        try:
            ok, detail = run(scenario, expect_degraded)
        except Exception as exc:  # report, then still run the next scenario
            ok, detail = False, f"{type(exc).__name__}: {exc}"
            chaos("reset")
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}  {scenario}  {detail}", flush=True)
    print(f"\n{sum(results)}/{len(results)} passed (llm={llm})")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
