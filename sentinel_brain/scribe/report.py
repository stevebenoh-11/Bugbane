"""Scribe: the downloadable Markdown incident report (`GET /api/incidents/{id}/report.md`).

Deterministic (no LLM, no clock: `generated_at` is passed in), so the same inputs always render the
same bytes. Every string that may come from telemetry or an LLM (titles, timeline messages,
evidence summaries, explanations, claims, params, reasons) goes through `md_text`: control/ANSI/
invisible characters stripped, whitespace collapsed, length capped, and the Markdown-active
characters backslash, pipe, backtick, square brackets and angle brackets escaped, so table rows
cannot be broken and no links, code spans or HTML can be injected.
Quarantined evidence is never rendered: only a `[QUARANTINED]` marker with its id.

Sections, in order: Summary, Timeline, Evidence, Hypotheses, Actions, Verification, Agent trace
summary, Cost and tokens, Knowledge base.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Final

from sentinel_brain.api.state import iso_z
from sentinel_brain.db.incident_repo import IncidentDetail
from sentinel_brain.db.models import TRACE_AGENTS
from sentinel_brain.investigation.sanitize import normalize_line

CELL_CAP: Final = 200
SUMMARY_CAP: Final = 300
EXPLANATION_CAP: Final = 600
TITLE_CAP: Final = 255
QUARANTINED: Final = "[QUARANTINED]"
QUARANTINED_CELL: Final = f"{QUARANTINED} content withheld (suspicious instruction-like telemetry)"
NA: Final = "n/a"
CHECK: Final = "✓"
CROSS: Final = "✗"
SECTIONS: Final = (
    "Summary",
    "Timeline",
    "Evidence",
    "Hypotheses",
    "Actions",
    "Verification",
    "Agent trace summary",
    "Cost and tokens",
    "Knowledge base",
)
_ESCAPES: Final = str.maketrans(
    {
        "\\": "\\\\",
        "|": "\\|",
        "`": "\\`",
        "[": "\\[",
        "]": "\\]",
        "<": "&lt;",
        ">": "&gt;",
    }
)


# --- formatting helpers ------------------------------------------------------------------------


def md_text(value: Any, cap: int = CELL_CAP) -> str:
    """Untrusted value -> one safe Markdown line (sanitized, capped, escaped). None -> ''."""
    if value is None:
        return ""
    return normalize_line(str(value), max_chars=cap).translate(_ESCAPES)


def _or_na(value: Any, cap: int = CELL_CAP) -> str:
    return md_text(value, cap) or NA


def format_duration(seconds: float | None) -> str:
    """42 -> `42s`, 185 -> `3m 05s`, 3725 -> `1h 02m 05s`; None/negative/NaN -> `n/a`."""
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return NA
    total = round(seconds)
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m {secs:02d}s"


def _num(value: Any, digits: int = 2) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | float):
        return f"{value:.{digits}f}" if math.isfinite(value) else NA
    return _or_na(value)


def _value(value: Any) -> str:
    """Criterion target/observed: numbers trimmed (`99.6`), strings escaped."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int | float):
        return f"{value:.4g}" if math.isfinite(value) else NA
    return _or_na(value)


def _yes_no(flag: bool) -> str:
    return "yes" if flag else "no"


def _params(params: Any) -> str:
    if not isinstance(params, Mapping) or not params:
        return "-"
    return md_text(", ".join(f"{k}={params[k]}" for k in sorted(params, key=str)), CELL_CAP)


def _row(*cells: str) -> str:
    return "| " + " | ".join(c if c else "-" for c in cells) + " |"


def _table(headers: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    return [_row(*headers), "|" + "|".join("---" for _ in headers) + "|"] + [_row(*r) for r in rows]


def _dicts(items: Any) -> list[Mapping[str, Any]]:
    return [i for i in items or [] if isinstance(i, Mapping)]


# --- sections ----------------------------------------------------------------------------------


def _summary(d: IncidentDetail) -> list[str]:
    security = (
        "YES: quarantined telemetry in the evidence; every action required approval"
        if d.security_flag
        else "no"
    )
    rating = d.feedback.get("rating") if isinstance(d.feedback, Mapping) else None
    rows = [
        ("Title", md_text(d.title, TITLE_CAP)),
        ("State", md_text(d.state)),
        ("Severity", md_text(d.severity)),
        ("Priority", f"{_num(d.priority_score, 1)} / 100"),
        ("Root service", _or_na(d.root_service)),
        ("Category", _or_na(d.category)),
        ("Confidence", _num(d.confidence)),
        ("RCA status", _or_na(d.rca_status)),
        ("Affected services", _or_na(", ".join(d.affected_services))),
        ("Opened", md_text(d.opened_at)),
        ("Resolved", _or_na(d.resolved_at)),
        ("MTTD", format_duration(d.mttd_s)),
        ("MTTR", format_duration(d.mttr_s)),
        ("Remediation attempts", str(d.attempts)),
        ("Degraded mode", _yes_no(d.degraded_mode)),
        ("Security flag", security),
        ("Operator feedback", _or_na(rating)),
    ]
    out = ["## Summary", ""]
    if d.degraded_mode:
        out += ["> DEGRADED MODE: the RCA came from the deterministic fallback, not the LLM.", ""]
    return [*out, *_table(("Field", "Value"), rows)]


def _timeline(d: IncidentDetail) -> list[str]:
    out = ["## Timeline", ""]
    if not d.timeline:
        return [*out, "_No timeline entries._"]
    rows = [
        (md_text(t.ts), md_text(t.kind), md_text(t.message, SUMMARY_CAP), md_text(t.ref))
        for t in d.timeline
    ]
    return out + _table(("Time (UTC)", "Event", "Message", "Ref"), rows)


def _evidence(d: IncidentDetail) -> list[str]:
    out = ["## Evidence", ""]
    items = _dicts(d.evidence)
    if not items:
        return [*out, "_No evidence collected._"]
    rows = []
    for ev in items:
        quarantined = bool(ev.get("quarantined"))
        summary = QUARANTINED_CELL if quarantined else md_text(ev.get("summary"), SUMMARY_CAP)
        rows.append(
            (md_text(ev.get("id")), md_text(ev.get("kind")), md_text(ev.get("source")), summary)
        )
    hidden = sum(1 for ev in items if ev.get("quarantined"))
    note = f"{hidden} evidence item(s) were quarantined as suspicious and are not reproduced here."
    return out + _table(("ID", "Kind", "Source", "Summary"), rows) + (["", note] if hidden else [])


def _claim_line(c: Mapping[str, Any]) -> str:
    mark = CHECK if c.get("verified") else CROSS
    ref = md_text(c.get("evidence_id"))
    line = f"- {mark} {_or_na(c.get('text'), SUMMARY_CAP)}" + (f" ({ref})" if ref else "")
    reason = md_text(c.get("reason"))
    if not c.get("verified") and reason:
        line += f": {reason}"
    return line


def _hypotheses(d: IncidentDetail) -> list[str]:
    out = ["## Hypotheses", "", f"RCA status: {_or_na(d.rca_status)}", ""]
    hyps = sorted(_dicts(d.hypotheses), key=lambda h: (h.get("rank") or 0, str(h.get("id"))))
    if not hyps:
        out += ["_No root-cause analysis recorded._"]
    for h in hyps:
        evidence = ", ".join(md_text(e) for e in h.get("evidence_ids") or []) or NA
        out += [
            f"### {h.get('rank', '?')}. {_or_na(h.get('root_service'))}:"
            f" {_or_na(h.get('category'))} ({_or_na(h.get('status'))})",
            "",
            f"- Confidence: final {_num(h.get('final_confidence'))} (LLM"
            f" {_num(h.get('llm_confidence'))}, grounding {_num(h.get('grounding_score'))},"
            f" heuristic {_num(h.get('heuristic_agreement'))}, KB {_num(h.get('kb_match'))})",
            f"- Evidence: {evidence}",
            f"- Explanation: {_or_na(h.get('explanation'), EXPLANATION_CAP)}",
            "",
        ]
        claims = _dicts(h.get("claims"))
        if claims:
            verified = sum(1 for c in claims if c.get("verified"))
            out += [f"Claims ({verified}/{len(claims)} grounded):", ""]
            out += [_claim_line(c) for c in claims]
        else:
            out += ["Claims: none."]
        out.append("")
    if d.missing_information:
        out += ["Missing information:", ""]
        out += [f"- {md_text(m, SUMMARY_CAP)}" for m in d.missing_information]
    while out and out[-1] == "":
        out.pop()
    return out


def _steps(steps: Any) -> str:
    parts = [f"{md_text(s.get('action_id'))}({_params(s.get('params'))})" for s in _dicts(steps)]
    return "; ".join(parts) or "-"


def _approvals_for(action_ref: Any, approvals: Sequence[Mapping[str, Any]]) -> str:
    parts = []
    for a in approvals:
        if a.get("action_id") != action_ref:
            continue
        status = md_text(a.get("status"))
        by = md_text(a.get("decided_by"))
        reason = md_text(a.get("reason"), 120)
        text = f"{md_text(a.get('id'))} {status}" + (f" by {by}" if by else "")
        parts.append(text + (f": {reason}" if reason else ""))
    return "; ".join(parts)


def _actions(
    d: IncidentDetail, plans: Sequence[Mapping[str, Any]], actions: Sequence[Mapping[str, Any]]
) -> list[str]:
    out = ["## Actions", ""]
    if plans:
        out += ["Plans:", ""]
        out += _table(
            ("Plan", "Hypothesis", "Steps", "Tier", "Policy", "Reasons"),
            [
                (
                    md_text(p.get("id")),
                    md_text(p.get("hypothesis_id")),
                    _steps(p.get("steps")),
                    md_text(p.get("risk_tier")),
                    md_text(p.get("policy_decision")),
                    md_text("; ".join(str(r) for r in p.get("policy_reasons") or [])),
                )
                for p in plans
            ],
        )
        out.append("")
    if not actions:
        return [*out, "_No actions were executed._"]
    approvals = _dicts(d.approvals)
    rows = []
    for a in actions:
        origin = md_text(a.get("origin"))
        if a.get("undo_of"):
            origin += f" (undo of {md_text(a.get('undo_of'))})"
        rows.append(
            (
                md_text(a.get("id")),
                md_text(a.get("action_id")),
                _params(a.get("params")),
                md_text(a.get("risk_tier")),
                md_text(a.get("state")),
                md_text(a.get("ticket_id"), 40),
                origin,
                _approvals_for(a.get("id"), approvals),
            )
        )
    return out + _table(
        ("ID", "Action", "Params", "Tier", "State", "Ticket", "Origin", "Approvals"), rows
    )


def _verification(verifications: Sequence[Mapping[str, Any]]) -> list[str]:
    out = ["## Verification", ""]
    if not verifications:
        return [*out, "_No verification ran._"]
    for v in verifications:
        outcome = md_text(v.get("outcome")) or "pending"
        out += [
            f"### {_or_na(v.get('id'))} (action {_or_na(v.get('action_id'))}): {outcome}",
            "",
            f"Window {_value(v.get('window_s'))} s, {_or_na(v.get('started_at'))} to"
            f" {md_text(v.get('finished_at')) or 'still running'}.",
            "",
        ]
        reason = md_text(v.get("reason"), SUMMARY_CAP)
        if reason:
            out += [f"Reason: {reason}", ""]
        criteria = _dicts(v.get("criteria"))
        if criteria:
            out += _table(
                ("Criterion", "Target", "Observed", "Result"),
                [
                    (
                        _or_na(c.get("label")),
                        _value(c.get("target")),
                        _value(c.get("observed")),
                        f"{CHECK} pass" if c.get("passed") else f"{CROSS} fail",
                    )
                    for c in criteria
                ],
            )
        else:
            out += ["_No criteria recorded._"]
        out.append("")
    final = md_text(verifications[-1].get("outcome")) or "pending"
    return [*out, f"Final verification outcome: {final}"]


def _trace(trace: Sequence[Mapping[str, Any]]) -> list[str]:
    out = ["## Agent trace summary", ""]
    if not trace:
        return [*out, "_No agent trace recorded._"]
    stats: dict[str, list[float]] = {}
    for t in trace:
        s = stats.setdefault(str(t.get("agent") or "unknown"), [0, 0, 0, 0, 0.0])
        s[0] += 1
        s[1] += 0 if t.get("ok", True) else 1
        s[2] += int(t.get("tokens_in") or 0)
        s[3] += int(t.get("tokens_out") or 0)
        s[4] += float(t.get("duration_ms") or 0.0)
    order = [a for a in TRACE_AGENTS if a in stats] + sorted(set(stats) - set(TRACE_AGENTS))
    rows = [
        (
            md_text(a),
            str(int(stats[a][0])),
            str(int(stats[a][1])),
            str(int(stats[a][2])),
            str(int(stats[a][3])),
            f"{stats[a][4]:.0f}",
        )
        for a in order
    ]
    totals = [sum(s[i] for s in stats.values()) for i in range(5)]
    rows.append(
        (
            "**total**",
            str(int(totals[0])),
            str(int(totals[1])),
            str(int(totals[2])),
            str(int(totals[3])),
            f"{totals[4]:.0f}",
        )
    )
    return out + _table(("Agent", "Steps", "Failed", "Tokens in", "Tokens out", "Time (ms)"), rows)


def _cost(d: IncidentDetail) -> list[str]:
    out = [
        "## Cost and tokens",
        "",
        f"- Tokens used: {d.tokens_used:,}",
        f"- LLM cost: ${d.llm_cost_usd:.4f}",
    ]
    if d.degraded_mode:
        out.append("- Degraded mode: the deterministic fallback produced the RCA.")
    return out


def _kb(kb_match: Mapping[str, Any] | None) -> list[str]:
    out = ["## Knowledge base", ""]
    if not kb_match:
        return [*out, "No similar past incident (similarity below 0.75)."]
    label = md_text(kb_match.get("label"), SUMMARY_CAP)
    if not label:
        action = md_text(kb_match.get("action_id") or kb_match.get("resolution_action_id"))
        ok = int(kb_match.get("success_count") or 0)
        total = ok + int(kb_match.get("failure_count") or 0)
        label = (
            f"Seen before: {_or_na(kb_match.get('incident_id'))}, resolved by {action or NA}"
            f" (success {ok}/{total})"
        )
    return [
        *out,
        f"{label}. Entry {_or_na(kb_match.get('entry_id'))},"
        f" similarity {_num(kb_match.get('similarity'))}.",
    ]


# --- entry point -------------------------------------------------------------------------------


def render_report(
    detail: IncidentDetail,
    *,
    trace: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    plans: list[dict[str, Any]],
    verifications: list[dict[str, Any]],
    kb_match: dict[str, Any] | None,
    generated_at: datetime,
) -> str:
    """Markdown incident report. Inputs are the docs/API.md shapes: `detail` from
    `IncidentRepo.incident_detail` (its `approvals` are joined to the actions), `trace` items from
    `list_trace` (pass all pages), `actions`/`plans`/`verifications` as the incident detail
    lists them, `kb_match` as `kb.repo.kb_match_out` (or None). Pure: same inputs, same output."""
    blocks = [
        [
            f"# Incident report {md_text(detail.id)}: {md_text(detail.title, TITLE_CAP)}",
            "",
            f"Generated by Sentinel Scribe at {iso_z(generated_at)}.",
        ],
        _summary(detail),
        _timeline(detail),
        _evidence(detail),
        _hypotheses(detail),
        _actions(detail, _dicts(plans), _dicts(actions)),
        _verification(_dicts(verifications)),
        _trace(_dicts(trace)),
        _cost(detail),
        _kb(kb_match),
    ]
    return "\n\n".join("\n".join(b) for b in blocks) + "\n"


__all__ = ["SECTIONS", "format_duration", "md_text", "render_report"]
