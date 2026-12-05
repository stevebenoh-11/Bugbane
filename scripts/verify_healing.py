"""Phase 6 acceptance (BUILD_PLAN Phase 6) on the live stack:

  V1 S8       payments v2 deployed "45 min ago" (D-005) -> restart_service tried automatically ->
              verification fails -> re-diagnosis -> rollback_deployment to v1 needs approval ->
              approved -> verification succeeds -> incident RESOLVED
  V2 S1 x2    orders memory leak -> restart -> verified -> RESOLVED, recorded in the knowledge base;
              the same fault again -> the new incident shows "Seen before: INC-xxxx"
  V3 report   GET /api/incidents/{id}/report.md has every section; GET /api/kb lists the entries;
              the audit chain is intact

Usage: `make verify-healing` (or `.venv/bin/python scripts/verify_healing.py V2`).
Faults are reset after each scenario. Never run chaos/reset by hand while this runs.
"""

from __future__ import annotations

import sys
import time
import urllib.request
from typing import Any

import _auth
import verify_remediation as vr

REPORT_SECTIONS = ("Summary", "Timeline", "Evidence", "Hypotheses", "Actions", "Verification")
RESOLVE_TIMEOUT_S = 600
S1_DETECT_TIMEOUT_S = 420  # a 0.5 MB/s leak needs a few minutes to look like a trend

seen: dict[str, str] = {}  # scenario -> incident id (V3 reads V1/V2's incidents)


def detail(ref: str) -> dict[str, Any]:
    return dict(vr.get(f"/api/incidents/{ref}"))


def wait_state(ref: str, states: set[str], timeout_s: float) -> dict[str, Any]:
    def probe() -> dict[str, Any] | None:
        d = detail(ref)
        return d if d["state"] in states else None

    return dict(vr.wait(f"{ref} to reach {'/'.join(sorted(states))}", timeout_s, probe, 10))


def verifications(ref: str) -> list[dict[str, Any]]:
    return list(detail(ref).get("verifications") or [])


def v1_s8() -> tuple[bool, str]:
    vr.wait_clean_slate()
    last = max((vr.num(i["id"]) for i in vr.incidents()), default=0)
    t0 = time.monotonic()
    vr.chaos("S8")
    inc = vr.new_incident(last, "payments")
    ref = inc["id"]
    seen["V1"] = ref
    print(f"  {ref} opened after {time.monotonic() - t0:.0f}s", flush=True)

    def first_verdict() -> list[dict[str, Any]]:
        return [v for v in verifications(ref) if v["outcome"] != "pending"]

    first = vr.wait("the first verification", vr.PLAN_TIMEOUT_S + 300, first_verdict, 10)[0]
    acts = vr.actions(ref)
    first_action = next((a for a in acts if a["id"] == first["action_id"]), {})
    print(
        f"  {first['id']} {first_action.get('action_id')} -> {first['outcome']}",
        flush=True,
    )

    def pending() -> list[dict[str, Any]]:
        items = vr.get("/api/approvals?pending=true")["items"]
        return [a for a in items if a["incident_id"] == ref]

    approval = vr.wait("the rollback approval", vr.PLAN_TIMEOUT_S, pending, 5)[0]
    what = approval["card"]["what"]
    print(f"  {approval['id']} pending: {what}", flush=True)
    vr.post(
        f"/api/approvals/{approval['id']}",
        {"decision": "approve", "reason": "restart did not help; v2 is the suspect (verify)"},
    )
    final = wait_state(ref, {"RESOLVED", "ESCALATED", "FAILED"}, RESOLVE_TIMEOUT_S)
    vers = verifications(ref)
    image = vr.compose_ps("payments", "{{.Image}}")
    kinds = [t["kind"] for t in final.get("timeline", [])]
    ok = (
        first_action.get("action_id") == "restart_service"
        and first["outcome"] in ("failed", "worse")
        and what["action_id"] == "rollback_deployment"
        and what["params"].get("target_version") == "v1"
        and [v["outcome"] for v in vers][-1:] == ["success"]
        and final["state"] == "RESOLVED"
        and image == "shoplite:v1"
        and "verification_failed" in kinds
    )
    return ok, (
        f"{ref} first={first_action.get('action_id')}:{first['outcome']} then "
        f"{what['action_id']} {what['params']} -> verifications="
        f"{[v['outcome'] for v in vers]} incident={final['state']} payments={image} "
        f"total={time.monotonic() - t0:.0f}s"
    )


def _s1_once(label: str) -> dict[str, Any]:
    vr.wait_clean_slate()
    last = max((vr.num(i["id"]) for i in vr.incidents()), default=0)
    t0 = time.monotonic()
    vr.chaos("S1")

    def probe() -> dict[str, Any] | None:
        for i in vr.incidents():
            if vr.num(i["id"]) > last and i.get("root_service") == "orders":
                return i
        return None

    ref = dict(vr.wait("an orders incident", S1_DETECT_TIMEOUT_S, probe, 10))["id"]
    print(f"  {label}: {ref} opened after {time.monotonic() - t0:.0f}s", flush=True)
    final = wait_state(ref, {"RESOLVED", "ESCALATED", "FAILED"}, RESOLVE_TIMEOUT_S)
    vers = [v["outcome"] for v in verifications(ref)]
    acts = [a["action_id"] for a in vr.actions(ref)]
    print(
        f"  {label}: {ref} {final['state']} actions={acts} verifications={vers} "
        f"kb_match={(final.get('kb_match') or {}).get('label')}",
        flush=True,
    )
    vr.reset()
    return final


def v2_s1_twice() -> tuple[bool, str]:
    first = _s1_once("run 1")
    seen["V2a"] = first["id"]
    second = _s1_once("run 2")
    seen["V2"] = second["id"]
    match = second.get("kb_match") or {}
    ok = (
        first["state"] == "RESOLVED"
        and bool(match)
        and match.get("incident_id") == first["id"]
        and "Seen before" in str(match.get("label", ""))
    )
    return ok, (
        f"run1={first['id']} {first['state']} run2={second['id']} {second['state']} "
        f"kb_match={match.get('entry_id')} sim={match.get('similarity')} "
        f"label={match.get('label')!r}"
    )


def v3_report() -> tuple[bool, str]:
    ref = seen.get("V1") or seen.get("V2") or vr.incidents()[0]["id"]
    req = urllib.request.Request(
        f"{vr.BRAIN}/api/incidents/{ref}/report.md", headers=_auth.headers(vr.BRAIN)
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        ctype = resp.headers.get("Content-Type", "")
        disp = resp.headers.get("Content-Disposition", "")
        body = resp.read().decode()
    missing = [s for s in REPORT_SECTIONS if f"## {s}" not in body]
    kb = vr.get("/api/kb")
    audit = vr.get("/api/audit/verify")
    ok = (
        ctype.startswith("text/markdown")
        and f"{ref}.md" in disp
        and not missing
        and kb["total"] > 0
        and bool(audit["intact"])
    )
    return ok, (
        f"{ref}.md {len(body)} chars missing={missing} kb_entries={kb['total']} "
        f"audit_intact={audit['intact']} entries={audit['entries']}"
    )


SCENARIOS = {"V1": v1_s8, "V2": v2_s1_twice, "V3": v3_report}


def main(argv: list[str]) -> int:
    names = argv or list(SCENARIOS)
    health = vr.get("/api/health")
    comps = health.get("components", {})
    print(
        f"executor={comps.get('executor')} llm={comps.get('llm')} "
        f"autonomy={health.get('autonomy_mode')} baseline={health.get('baseline', {}).get('state')}"
    )
    if comps.get("executor") != "ok":
        print("FAIL  executor is not ok")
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
            if name != "V3":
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
