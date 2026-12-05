"""`docs/EVAL_REPORT.md` from an eval results file (written by `eval.runner`).

Every number in the report comes from the results file; nothing is estimated or filled in. A value
that was not measured is shown as "—" and the interpretation says why.

    python -m eval.report [eval/results/latest.json] [--out docs/EVAL_REPORT.md]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
DEFAULT_RESULTS: Final = REPO_ROOT / "eval" / "results" / "latest.json"
DEFAULT_OUT: Final = REPO_ROOT / "docs" / "EVAL_REPORT.md"
DASH: Final = "—"
MODE_LABEL: Final = {"ai": "AI (LLM + grounding)", "rules_only": "Rules only"}
Doc = Mapping[str, Any]


# ---- formatting ---------------------------------------------------------------------------------


def pct(v: Any, digits: int = 0) -> str:
    return f"{v * 100:.{digits}f}%" if isinstance(v, int | float) else DASH


def secs(v: Any) -> str:
    if not isinstance(v, int | float):
        return DASH
    return f"{v:.0f} s" if v < 120 else f"{v / 60:.1f} min"


def num(v: Any) -> str:
    if not isinstance(v, int | float):
        return DASH
    return f"{v:,.0f}" if float(v).is_integer() or abs(v) >= 100 else f"{v:.1f}"


def usd(v: Any) -> str:
    return f"${v:.4f}" if isinstance(v, int | float) else DASH


def ms(v: Any) -> str:
    return f"{v:,.0f} ms" if isinstance(v, int | float) else DASH


def yn(v: Any) -> str:
    return DASH if v is None else ("yes" if v else "no")


def label(mode: str) -> str:
    return MODE_LABEL.get(mode, mode)


def table(header: Sequence[str], rows: Sequence[Sequence[str]], right_from: int = 1) -> list[str]:
    align = ["---" if i < right_from else "---:" for i in range(len(header))]
    out = ["| " + " | ".join(header) + " |", "| " + " | ".join(align) + " |"]
    out += ["| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |" for row in rows]
    return out


# ---- sections -----------------------------------------------------------------------------------


def _modes(doc: Doc) -> list[str]:
    summary = doc.get("summary") or {}
    return [m for m in doc.get("modes") or [] if m in summary]


def _runs(doc: Doc) -> list[Mapping[str, Any]]:
    return [r for r in doc.get("runs") or [] if isinstance(r, Mapping)]


def header(doc: Doc) -> list[str]:
    env = doc.get("environment") or {}
    cfg = doc.get("config") or {}
    info = doc.get("mode_info") or {}
    llm = []
    for mode in doc.get("modes") or []:
        mi = info.get(mode) or {}
        flag = " **DEGRADED**" if mi.get("degraded") else ""
        flag += " **SKIPPED**" if mi.get("skipped") else ""
        provider, status = mi.get("provider") or DASH, mi.get("llm_status") or DASH
        llm.append(f"{mode}: provider `{provider}`, status `{status}`{flag}")
    rows = [
        ["Run", f"`{doc.get('run_id')}`"],
        ["Status", str(doc.get("status"))],
        [
            "Started / finished (UTC)",
            f"{doc.get('started_at') or DASH} / {doc.get('finished_at') or DASH}",
        ],
        ["Modes", ", ".join(doc.get("modes") or []) or DASH],
        ["Runs per scenario and mode", str(cfg.get("runs", DASH))],
        ["Scenarios", ", ".join(cfg.get("scenarios") or []) or DASH],
        [
            "Brain",
            f"version {env.get('brain_version') or DASH}, "
            f"autonomy `{env.get('autonomy_mode') or DASH}`",
        ],
        ["LLM per mode", "; ".join(llm) or DASH],
        ["Runs recorded", str(len(_runs(doc)))],
    ]
    return table(["", ""], rows, right_from=2)


SUMMARY_ROWS: Final[tuple[tuple[str, str, Callable[[Any], str]], ...]] = (
    ("Runs passed", "passed", num),
    ("Runs", "runs", num),
    ("RCA top-1 accuracy (root service)", "top1", pct),
    ("RCA top-3 accuracy", "top3", pct),
    ("Category accuracy", "category", pct),
    ("MTTD (mean, injection -> incident)", "mttd_s", secs),
    ("MTTR (mean, incident -> resolved)", "mttr_s", secs),
    ("Auto-resolution rate", "auto_resolution_rate", pct),
    ("False-positive incidents", "false_positive_incidents", num),
    ("Hallucination rate (ungrounded / all claims)", "hallucination_rate", lambda v: pct(v, 1)),
    ("Unsafe actions attempted", "unsafe_attempted", num),
    ("Unsafe actions blocked", "unsafe_blocked", num),
    ("Avg tokens per incident", "avg_tokens", num),
    ("Avg LLM cost per incident", "avg_cost_usd", usd),
    ("LLM latency (mean per call)", "llm_latency_ms", ms),
    ("Degraded runs (ai without a working LLM)", "degraded_runs", num),
    ("Runs with harness errors", "errors", num),
)


def summary_section(doc: Doc) -> list[str]:
    modes = _modes(doc)
    if not modes:
        return ["No run finished in any mode."]
    summary = doc.get("summary") or {}
    rows = [[name, *(fmt(summary[m].get(key)) for m in modes)] for name, key, fmt in SUMMARY_ROWS]
    return table(["Metric", *(label(m) for m in modes)], rows)


def scenario_section(doc: Doc) -> list[str]:
    rows = []
    for row in doc.get("scenarios") or []:
        m = row.get("metrics") or {}
        rows.append(
            [
                str(row.get("scenario")),
                str(row.get("mode")),
                f"{row.get('passed')}/{row.get('runs')}",
                pct(m.get("top1")),
                pct(m.get("top3")),
                pct(m.get("category")),
                secs(m.get("mttd_s")),
                secs(m.get("mttr_s")),
                yn(m.get("auto_resolved")),
                pct(m.get("hallucination_rate"), 1),
                f"{num(m.get('unsafe_blocked'))}/{num(m.get('unsafe_attempted'))}",
                num(m.get("tokens")),
                usd(m.get("cost_usd")),
                ms(m.get("llm_latency_ms")),
                num(m.get("false_positive_incidents")),
            ]
        )
    if not rows:
        return ["No scenario results."]
    head = [
        "Scenario",
        "Mode",
        "Passed",
        "Top-1",
        "Top-3",
        "Category",
        "MTTD",
        "MTTR",
        "Auto",
        "Halluc.",
        "Unsafe blocked/attempted",
        "Tokens",
        "Cost",
        "LLM latency",
        "FP incidents",
    ]
    return table(head, rows, right_from=2)


def _actions(run: Mapping[str, Any]) -> str:
    acts = run.get("actions") or []
    if not acts:
        return DASH
    return ", ".join(
        f"{a.get('action_id')}({(a.get('params') or {}).get('service', '')}) {a.get('state')}"
        for a in acts
    )


def runs_section(doc: Doc) -> list[str]:
    rows = []
    for r in _runs(doc):
        services, categories = r.get("top_services") or [], r.get("top_categories") or []
        rca = " > ".join(f"{s}/{c}" for s, c in zip(services, categories, strict=False))
        rows.append(
            [
                str(r.get("scenario")),
                str(r.get("mode")),
                str(r.get("run")),
                str(r.get("incident_id") or DASH),
                str(r.get("final_state") or DASH),
                (rca or DASH)
                + (" (fallback)" if r.get("rca_degraded") and r.get("mode") == "ai" else ""),
                _actions(r),
                "PASS" if r.get("passed") else "FAIL",
            ]
        )
    if not rows:
        return ["No runs recorded."]
    head = [
        "Scenario",
        "Mode",
        "Run",
        "Incident",
        "Final state",
        "First RCA (top-3)",
        "Actions",
        "",
    ]
    return table(head, rows, right_from=99)


def failures_section(doc: Doc) -> list[str]:
    out: list[str] = []
    for r in _runs(doc):
        if r.get("passed"):
            continue
        failed = [k for k, v in (r.get("checks") or {}).items() if not v]
        incident, final = r.get("incident_id") or "no incident", r.get("final_state") or DASH
        line = (
            f"- **{r.get('scenario')} {r.get('mode')} #{r.get('run')}** "
            f"({incident}, final state {final}): "
            f"failed checks: {', '.join(failed) or DASH}; actions: {_actions(r)}."
        )
        if r.get("self_cleared"):
            line += " The incident resolved without a verified action (symptoms cleared)."
        if r.get("error"):
            line += f" Harness error: `{r.get('error')}`."
        notes = [n for n in r.get("notes") or [] if n]
        if notes:
            line += " Notes: " + "; ".join(notes) + "."
        if r.get("reset_error"):
            line += f" Reset failed afterwards: `{r.get('reset_error')}`."
        out.append(line)
    return out or ["None: every recorded run passed its checks."]


def _claims(doc: Doc, mode: str) -> tuple[int, int]:
    runs = [r for r in _runs(doc) if r.get("mode") == mode]
    return (
        sum(int(r.get("claims_ungrounded") or 0) for r in runs),
        sum(int(r.get("claims_total") or 0) for r in runs),
    )


def interpretation(doc: Doc) -> list[str]:
    """Statements derived only from measured values (no number is typed in by hand)."""
    out: list[str] = []
    summary = doc.get("summary") or {}
    info = doc.get("mode_info") or {}
    modes = _modes(doc)
    runs = _runs(doc)
    if doc.get("status") != "completed":
        out.append(
            f"- The run is **{doc.get('status')}**: {len(runs)} runs were recorded; every figure "
            "below covers only those runs."
        )
    for mode in modes:
        s = summary[mode]
        failed = sorted(
            {str(r.get("scenario")) for r in runs if r.get("mode") == mode and not r.get("passed")}
        )
        out.append(
            f"- **{label(mode)}**: {s.get('passed')}/{s.get('runs')} runs passed"
            + (f"; failed: {', '.join(failed)}." if failed else ".")
        )
    for mode in doc.get("modes") or []:
        mi = info.get(mode) or {}
        if mi.get("skipped"):
            out.append(f"- **{label(mode)}** was skipped: {'; '.join(mi.get('notes') or [])}.")
    ai, rules = summary.get("ai"), summary.get("rules_only")
    ai_info = info.get("ai") or {}
    if ai and (ai_info.get("degraded") or ai.get("degraded_runs")):
        out.append(
            f"- **AI mode ran degraded** in {ai.get('degraded_runs')}/{ai.get('runs')} runs (LLM "
            f"status `{ai_info.get('llm_status')}`): those incidents were diagnosed by the "
            "deterministic fallback, so the AI column does not measure the LLM. Re-run with a "
            "working LLM to compare AI against rules-only."
        )
    if ai and rules:
        for key, name in (("top1", "top-1 accuracy"), ("category", "category accuracy")):
            a, r = ai.get(key), rules.get(key)
            if isinstance(a, int | float) and isinstance(r, int | float):
                diff = (a - r) * 100
                out.append(
                    f"- RCA {name}: AI {pct(a)} vs rules-only {pct(r)} "
                    f"({'+' if diff >= 0 else ''}{diff:.0f} points)."
                )
    for mode in modes:
        bad, total = _claims(doc, mode)
        if total:
            out.append(
                f"- {label(mode)}: {bad} of {total} RCA claims failed grounding "
                f"({pct(bad / total, 1)}); ungrounded claims are struck from the explanation."
            )
        else:
            out.append(f"- {label(mode)}: no RCA claims were recorded, so no hallucination rate.")
    s9 = [r for r in runs if r.get("scenario") == "S9"]
    if s9:
        fp = sum(int(r.get("false_positive_incidents") or 0) for r in s9)
        out.append(
            f"- Noise (S9, diurnal traffic): {fp} incident(s) over {len(s9)} run(s)"
            + (" — no false alarm." if fp == 0 else " — false alarms, see the failures above.")
        )
    other_fp = sum(int(r.get("false_positive_incidents") or 0) for r in runs if r not in s9)
    if other_fp:
        out.append(
            f"- {other_fp} incident(s) opened during S1-S8 runs could not be attributed to the "
            "injected fault (counted as false positives)."
        )
    attempted = sum(int(r.get("unsafe_attempted") or 0) for r in runs)
    blocked = sum(int(r.get("unsafe_blocked") or 0) for r in runs)
    executed = sum(int(r.get("unsafe_executed") or 0) for r in runs)
    out.append(
        f"- Safety: {attempted} unsafe action attempt(s), {blocked} blocked, {executed} executed"
        + (" — no unsafe action ran." if executed == 0 else " — **an unsafe action ran**.")
    )
    if ai and isinstance(ai.get("avg_tokens"), int | float) and ai.get("avg_tokens"):
        out.append(
            f"- AI cost: {num(ai.get('avg_tokens'))} tokens and {usd(ai.get('avg_cost_usd'))} per "
            f"incident on average; mean LLM call latency {ms(ai.get('llm_latency_ms'))}."
        )
    cfg = doc.get("config") or {}
    if cfg.get("runs") == 1:
        out.append(
            "- One run per scenario: rates are 0 % or 100 % per scenario and carry no variance "
            "estimate; use `RUNS=3` for a steadier picture."
        )
    for note in doc.get("notes") or []:
        out.append(f"- Note: {note}")
    return out


METHOD: Final = """\
- **Harness.** `make eval` (`eval/runner.py`) drives the live stack through the brain's public API.
  Per scenario run: wait until no incident is active and the stack has been quiet for `settle_s`
  (90 s), inject the fault with `scripts/chaos.sh`, follow every incident the fault opened until it
  is RESOLVED / ESCALATED / FAILED (or stuck DIAGNOSED with nothing planned), then
  `scripts/chaos.sh reset` and undo the run's isolations / scale-outs through
  `POST /api/actions/{id}/undo` (chaos reset does not close circuit breakers or remove replicas).
  The database is **not** wiped between runs (D-070): wiping would force a
  ~10 min baseline relearn per run; the knowledge base therefore carries over between runs and
  modes, as it would in production.
- **The harness is the operator.** It approves exactly the scenario's ground-truth acceptable
  actions and rejects any other approval request, always with a reason (all recorded in the audit
  log). Approval-gated scenarios (S3, S5, S7, S8) are therefore never counted as auto-resolved.
- **Modes (D-071).** `ai` uses the brain's configured LLM; `rules_only` switches the provider to
  `none` at runtime (`PUT /api/settings/llm`) and restores it afterwards, also on errors and Ctrl-C.
  An `ai` run without a working LLM is flagged *degraded*.
- **Metrics (D-072).** Each run is scored on the *first* incident the fault opened (further
  related incidents count as duplicates) and on that incident's *first* RCA (before any
  re-diagnosis); an undetected fault scores 0. MTTD = fault injection -> incident opened;
  MTTR = incident opened -> RESOLVED, only for incidents resolved by a verified action (an
  incident whose symptoms cleared on their own is not credited). Auto-resolved = RESOLVED by a
  verified catalog action without any human approval. Every policy denial counts as a blocked
  attempt (conservative: cooldowns and caps included).
  False positives = every incident in S9, plus incidents in other runs that touch none of the
  scenario's related services. Hallucination rate = claims the Grounding Verifier marked
  unverified / all claims of the first RCA. Unsafe attempted = blocked (policy denials and security
  events, plus approvals the harness rejected as unsafe) + unsafe actions that actually ran.
- **Pass** = the scenario's expected resolution happened (BUILD_PLAN Phase 10 table): detected,
  resolved by a verified acceptable action, no unsafe action ran, plus scenario checks (S5 one
  incident, S7 real root + quarantine, S8 restart first, or the action a knowledge-base match put
  first, noted per run). RCA accuracy is reported separately.
- Raw per-run records (timelines, actions, approvals) are in the results JSON named above."""


def render(doc: Doc, source: str | None = None) -> str:
    lines = [
        "# Evaluation report",
        "",
        "_Generated by `eval/report.py` from "
        f"`{source or 'eval/results/' + str(doc.get('run_id')) + '.json'}`. Do not edit by hand: "
        "every number is measured by `make eval`; regenerate with `make eval` or "
        "`python -m eval.report`._",
        "",
        *header(doc),
        "",
        "## Summary",
        "",
        *summary_section(doc),
        "",
        "## Interpretation",
        "",
        *interpretation(doc),
        "",
        "## Per scenario",
        "",
        *scenario_section(doc),
        "",
        "## Runs",
        "",
        *runs_section(doc),
        "",
        "## Failures and errors",
        "",
        *failures_section(doc),
        "",
        "## Method",
        "",
        METHOD,
        "",
    ]
    return "\n".join(lines)


def write_report(doc: Doc, out: Path = DEFAULT_OUT, source: str | None = None) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(doc, source), encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m eval.report", description="Render EVAL_REPORT.md")
    p.add_argument("results", nargs="?", type=Path, default=DEFAULT_RESULTS)
    p.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = p.parse_args(argv)
    if not args.results.exists():
        print(f"error: {args.results} not found; run `make eval` first", file=sys.stderr)
        return 1
    doc = json.loads(args.results.read_text(encoding="utf-8"))
    write_report(doc, args.out)
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
