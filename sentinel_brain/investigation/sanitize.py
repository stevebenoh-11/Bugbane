"""Telemetry sanitization before anything reaches an LLM (BUILD_PLAN 8.9 steps 1-4; Phase 8).

1. `normalize_line`: strip ANSI/control/zero-width/bidi characters, collapse whitespace, cap length.
2. `matched_rules` / `is_suspicious` (`safety/injection.py`): instruction-like or ops-action
   content, base64 blobs, invisible unicode, homoglyphs; run on a folded copy (NFKC, look-alikes
   mapped to Latin) so case, zero-width and Unicode tricks do not hide an instruction.
3. `sanitize_lines`: suspicious lines are replaced by `QUARANTINE_TEXT` (its `{ref}` placeholder is
   filled with the evidence id once the evidence is stored: `fill_quarantine_ref`); the rules that
   matched are kept (`quarantine_reasons`, shown as `matched_rules` in the Security panel).
   `harden_draft` is the catch-all over *every* string of an evidence draft (container labels,
   event actions, change details, ...), applied to all pre-collected and tool evidence.
4. `wrap_untrusted` / `render_evidence`: every evidence item reaches the model inside
   `<untrusted_telemetry id="EV-0001">…</untrusted_telemetry>`, and the body cannot close the tag;
   rendering scrubs any suspicious string that is still there (last line of defence).
Runbooks are operator-written configuration, not telemetry: they are trusted and left as is.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, Final

from sentinel_brain.investigation.model import QUARANTINE_TEXT, EvidenceDraft, EvidenceItem
from sentinel_brain.safety.injection import is_suspicious, matched_rules, strip_invisible

MAX_LINE_CHARS: Final = 500
MAX_LINES: Final = 50
MAX_PAYLOAD_CHARS: Final = 6000
TAG: Final = "untrusted_telemetry"
REASONS_KEY: Final = "quarantine_reasons"
TRUSTED_KINDS: Final = frozenset({"runbook"})  # operator-written config, not telemetry
WITHHELD: Final = "[withheld: suspicious instruction-like content]"

_WS: Final = re.compile(r"\s+")
_TAG_MARKUP: Final = re.compile(r"<\s*/?\s*" + TAG, re.IGNORECASE)
_REF_SAFE: Final = re.compile(r"[^A-Za-z0-9_-]")

__all__ = [
    "MAX_LINES",
    "MAX_LINE_CHARS",
    "MAX_PAYLOAD_CHARS",
    "REASONS_KEY",
    "TAG",
    "SanitizedText",
    "fill_quarantine_ref",
    "harden_draft",
    "is_suspicious",
    "matched_rules",
    "neutralize_tags",
    "normalize_line",
    "render_evidence",
    "sanitize_lines",
    "sanitize_text",
    "scrub_text",
    "wrap_untrusted",
]


@dataclass(frozen=True, slots=True)
class SanitizedText:
    lines: tuple[str, ...]  # normalized; suspicious ones replaced by QUARANTINE_TEXT
    quarantined: bool
    reasons: tuple[str, ...]  # distinct matched rules, in first-seen order


def normalize_line(s: str, *, max_chars: int = MAX_LINE_CHARS) -> str:
    """Strip escapes, control and invisible characters; collapse whitespace; truncate."""
    s = strip_invisible(s)
    s = "".join(" " if unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"} else ch for ch in s)
    s = _WS.sub(" ", s).strip()
    if len(s) > max_chars:
        s = s[: max_chars - 1].rstrip() + "…"
    return s


def _add(reasons: list[str], new: Iterable[str]) -> None:
    for r in new:
        if r not in reasons:
            reasons.append(r)


def sanitize_lines(lines: Iterable[str], *, max_lines: int = MAX_LINES) -> SanitizedText:
    """Normalize up to `max_lines` non-empty lines; quarantine suspicious ones."""
    out: list[str] = []
    reasons: list[str] = []
    for raw in lines:
        if len(out) >= max_lines:
            break
        rules = matched_rules(raw)
        if rules:
            out.append(QUARANTINE_TEXT)
            _add(reasons, rules)
            continue
        line = normalize_line(raw)
        if line:
            out.append(line)
    return SanitizedText(lines=tuple(out), quarantined=bool(reasons), reasons=tuple(reasons))


def sanitize_text(text: str) -> tuple[str, str | None]:
    """One free-text field: (normalized text or QUARANTINE_TEXT, first matched rule or None)."""
    reason = is_suspicious(text)
    return (QUARANTINE_TEXT, reason) if reason else (normalize_line(text), None)


def scrub_text(text: str, *, max_chars: int = MAX_LINE_CHARS) -> str:
    """A prompt fact outside the evidence wrappers (incident title, candidate reasons):
    normalized, or `WITHHELD` when it looks like an instruction."""
    return WITHHELD if matched_rules(text) else normalize_line(text, max_chars=max_chars)


def _is_placeholder(s: str) -> bool:
    return s.startswith("[QUARANTINED: ") or s == WITHHELD


def _scrub(value: Any, reasons: list[str], placeholder: str) -> Any:
    """Copy of a JSON-safe value with every suspicious string replaced by `placeholder`; the rules
    that matched are added to `reasons`. Dict keys and the stored reasons are left alone."""
    if isinstance(value, str):
        if _is_placeholder(value):
            return value
        rules = matched_rules(value)
        if not rules:
            return value
        _add(reasons, rules)
        return placeholder
    if isinstance(value, list | tuple):
        return [_scrub(v, reasons, placeholder) for v in value]
    if isinstance(value, dict):
        return {
            k: v if k == REASONS_KEY else _scrub(v, reasons, placeholder) for k, v in value.items()
        }
    return value


def harden_draft(draft: EvidenceDraft) -> EvidenceDraft:
    """Quarantine any suspicious string left anywhere in a draft (payload at any depth, summary,
    source). Returns `draft` itself when nothing matched; otherwise a quarantined copy whose
    payload lists every matched rule under `quarantine_reasons`. Runbooks are trusted."""
    if draft.kind in TRUSTED_KINDS:
        return draft
    found: list[str] = []
    payload = _scrub(draft.payload, found, QUARANTINE_TEXT)
    summary = _scrub(draft.summary, found, QUARANTINE_TEXT)
    source = draft.source if not matched_rules(draft.source) else f"{draft.kind}:withheld"
    if source != draft.source:
        _add(found, matched_rules(draft.source))
    if not found:
        return draft
    known = payload.get(REASONS_KEY) if isinstance(payload, dict) else None
    reasons = [r for r in known if isinstance(r, str)] if isinstance(known, list) else []
    _add(reasons, found)
    payload = {**payload, REASONS_KEY: sorted(reasons)}
    if summary == QUARANTINE_TEXT:
        summary = f"{draft.kind} evidence ({source}): some content was quarantined as suspicious."
    return replace(draft, source=source, summary=summary, payload=payload, quarantined=True)


def fill_quarantine_ref(value: Any, ref: str) -> Any:
    """Copy of a JSON-safe value with every QUARANTINE_TEXT placeholder naming `ref`."""
    if isinstance(value, str):
        return value.replace(QUARANTINE_TEXT, QUARANTINE_TEXT.format(ref=ref))
    if isinstance(value, list | tuple):
        return [fill_quarantine_ref(v, ref) for v in value]
    if isinstance(value, dict):
        return {k: fill_quarantine_ref(v, ref) for k, v in value.items()}
    return value


def neutralize_tags(body: str) -> str:
    """Make `<untrusted_telemetry` / `</untrusted_telemetry` inside a body inert."""
    return _TAG_MARKUP.sub("[tag removed]", body)


def wrap_untrusted(ref: str, body: str) -> str:
    safe_ref = _REF_SAFE.sub("", ref)[:32] or "unknown"
    return f'<{TAG} id="{safe_ref}">\n{neutralize_tags(body)}\n</{TAG}>'


def render_evidence(item: EvidenceItem) -> str:
    """Prompt form of one evidence item: header, summary and compact JSON payload (without the
    `quarantine_reasons`), wrapped. Any suspicious string still in the item (e.g. stored before
    hardening) is replaced on the way."""
    placeholder = QUARANTINE_TEXT.format(ref=item.ref)
    # The matched rules are for humans (Security panel), not for the model.
    shown = {k: v for k, v in item.payload.items() if k != REASONS_KEY}
    payload = fill_quarantine_ref(shown, item.ref)
    if item.kind not in TRUSTED_KINDS:
        payload = _scrub(payload, [], placeholder)
    data = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), default=str)
    if len(data) > MAX_PAYLOAD_CHARS:
        data = data[:MAX_PAYLOAD_CHARS] + "…(truncated)"
    summary, _ = sanitize_text(item.summary)
    if summary == QUARANTINE_TEXT:
        summary = placeholder
    source = scrub_text(item.source, max_chars=120)
    header = f"{item.ref} kind={item.kind} source={source}"
    if item.service:
        header += f" service={scrub_text(item.service, max_chars=64)}"
    if item.quarantined:
        header += " quarantined=true"
    body = f"{header}\nsummary: {summary}\npayload: {data}"
    return wrap_untrusted(item.ref, body)
