#!/usr/bin/env python3
"""Phase 9 acceptance on the live stack (BUILD_PLAN Phase 9, D-065..D-067).

P1  S1: the incident is opened from the memory-trend prediction ("... predicted in ~ETA"), Sentinel
    restarts orders before the limit, and the prediction ends `averted` with a positive margin; the
    category stays resource_exhaustion.
P2  `GET /api/cost` answers with the LLM and infra sections.
P3  Ask Sentinel on that incident: an answer whose citations are evidence of the incident (with the
    LLM disabled it must say so: `degraded: true`).
P4  Priority: the incident list sorted by priority is in descending score order, each with a
    breakdown.

Usage: python scripts/verify_differentiators.py [P1 P2 P3 P4]   (P3 reuses the P1 incident).
"""

from __future__ import annotations

import sys
import time
from typing import Any

import verify_remediation as vr

DETECT_TIMEOUT_S = 420  # 0.5 MB/s needs a few minutes to become a trend (D-004)
RESOLVE_TIMEOUT_S = 600

State = dict[str, Any]


def detail(ref: str) -> dict[str, Any]:
    return dict(vr.get(f"/api/incidents/{ref}"))


def p1_predictive(state: State) -> tuple[bool, str]:
    vr.wait_clean_slate()
    last = max((vr.num(i["id"]) for i in vr.incidents()), default=0)
    t0 = time.monotonic()
    vr.chaos("S1")
    try:

        def opened() -> dict[str, Any] | None:
            for i in vr.incidents():
                if vr.num(i["id"]) > last and i.get("root_service") == "orders":
                    return i
            return None

        ref = str(vr.wait("an orders incident", DETECT_TIMEOUT_S, opened, 10)["id"])
        state["incident"] = ref
        first = detail(ref)
        print(f"  {ref} opened after {time.monotonic() - t0:.0f}s: {first['title']!r}", flush=True)

        def done() -> dict[str, Any] | None:
            d = detail(ref)
            return d if d["state"] in vr.TERMINAL else None

        final = vr.wait(f"{ref} to close", RESOLVE_TIMEOUT_S, done, 10)
        pred = final.get("prediction") or {}
        acts = [a["action_id"] for a in vr.actions(ref)]
        reasons = " ".join(
            str(s.get("rationale", "")) for p in final.get("plans", []) for s in p.get("steps", [])
        )
        ok = (
            "predicted" in str(first["title"]).lower()
            and final["state"] == "RESOLVED"
            and final.get("category") == "resource_exhaustion"
            and pred.get("status") == "averted"
            and (pred.get("margin_s") or 0) > 0
            and "restart_service" in acts
        )
        return ok, (
            f"{ref} title={first['title']!r} state={final['state']} "
            f"category={final.get('category')} "
            f"prediction={pred.get('status')} margin_s={pred.get('margin_s')} "
            f"preempted_by={pred.get('preempted_action')} actions={acts} "
            f"pre-emptive reason={'pre-emptive' in reasons}"
        )
    finally:
        vr.reset()


def p2_cost(state: State) -> tuple[bool, str]:
    cost = vr.get("/api/cost")
    llm, infra = cost.get("llm") or {}, cost.get("infra") or {}
    ok = "budget" in llm and "routing" in llm and "recommendations" in infra
    return ok, (
        f"llm.status={llm.get('status')} spent={(llm.get('budget') or {}).get('spent_usd')} "
        f"routing={(llm.get('routing') or {}).get('rca_model')} "
        f"infra recommendations={len(infra.get('recommendations', []))} "
        f"potential=${infra.get('potential_savings_usd_month')}/month"
    )


def p3_ask(state: State) -> tuple[bool, str]:
    ref = state.get("incident") or next(
        (i["id"] for i in vr.incidents() if i["state"] == "RESOLVED"), None
    )
    if ref is None:
        return False, "no incident to ask about"
    d = detail(ref)
    ev_ids = {e["id"] for e in d.get("evidence", [])}
    ans = vr.post(f"/api/incidents/{ref}/ask", {"question": "Why did this happen? What fixed it?"})
    cited = [c["id"] for c in ans.get("citations", [])]
    llm_off = vr.get("/api/health")["components"].get("llm") != "ok"
    ok = bool(ans.get("answer")) and bool(cited) and set(cited) <= ev_ids
    ok = ok and (ans.get("degraded") is True if llm_off else True)
    return ok, (
        f"{ref} mode={ans.get('mode')} degraded={ans.get('degraded')} reason={ans.get('reason')} "
        f"citations={cited} answer={str(ans.get('answer'))[:140]!r}"
    )


def p4_priority(state: State) -> tuple[bool, str]:
    items = vr.get("/api/incidents?sort=priority&limit=20")["items"]
    scores = [float(i.get("priority_score") or 0) for i in items]
    with_breakdown = sum(1 for i in items if i.get("priority_breakdown"))
    ok = scores == sorted(scores, reverse=True) and with_breakdown == len(items) and bool(items)
    return ok, f"{len(items)} incidents, scores={scores[:6]}..., with breakdown={with_breakdown}"


SCENARIOS = {"P1": p1_predictive, "P2": p2_cost, "P3": p3_ask, "P4": p4_priority}


def main(argv: list[str]) -> int:
    names = argv or list(SCENARIOS)
    health = vr.get("/api/health")
    print(
        f"executor={health['components'].get('executor')} llm={health['components'].get('llm')} "
        f"autonomy={health.get('autonomy_mode')} "
        f"baseline={health.get('baseline', {}).get('state')}",
        flush=True,
    )

    def baseline_ready() -> bool:
        b = vr.get("/api/health").get("baseline", {})
        if b.get("state") != "ready":
            print(f"  baseline learning ({b.get('progress', 0):.0%}) ...", flush=True)
        return bool(b.get("state") == "ready")

    vr.wait("the brain baseline", 900, baseline_ready, every_s=15)
    state: State = {}
    passed = 0
    for name in names:
        try:
            ok, msg = SCENARIOS[name](state)
        except Exception as exc:  # report and continue with the next check
            ok, msg = False, f"error: {exc}"
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}  {msg}", flush=True)
    print(f"{passed}/{len(names)} passed")
    return 0 if passed == len(names) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
