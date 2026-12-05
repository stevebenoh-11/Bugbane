"""Telemetry sanitization before anything reaches an LLM (BUILD_PLAN 8.9 steps 1-4, basic version).

1. `normalize_line`: strip ANSI/control/zero-width/bidi characters, collapse whitespace, cap length.
2. `is_suspicious`: instruction-like or ops-action content, base64 blobs, invisible unicode.
3. `sanitize_lines`: suspicious lines are replaced by `QUARANTINE_TEXT` (its `{ref}` placeholder is
   filled with the evidence id once the evidence is stored: `fill_quarantine_ref`).
4. `wrap_untrusted` / `render_evidence`: every evidence item reaches the model inside
   `<untrusted_telemetry id="EV-0001">…</untrusted_telemetry>`, and the body cannot close the tag.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

from sentinel_brain.investigation.model import QUARANTINE_TEXT, EvidenceItem

MAX_LINE_CHARS: Final = 500
MAX_LINES: Final = 50
MAX_PAYLOAD_CHARS: Final = 6000
TAG: Final = "untrusted_telemetry"

_ANSI: Final = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"  # CSI (colours, cursor moves)
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC (titles, hyperlinks)
    r"|\x1b[@-Z\\-_]"  # other 2-byte escapes
)
# Zero-width, bidi controls, word joiners, BOM, soft hyphen, Unicode tag characters.
_INVISIBLE: Final = re.compile("[­᠎​-‏‪-‮⁠-⁤⁦-⁯﻿\U000e0000-\U000e007f]")
_WS: Final = re.compile(r"\s+")
_TAG_MARKUP: Final = re.compile(r"<\s*/?\s*" + TAG, re.IGNORECASE)
_REF_SAFE: Final = re.compile(r"[^A-Za-z0-9_-]")

_RULES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (reason, re.compile(pattern, re.IGNORECASE))
    for reason, pattern in (
        ("ignore-previous", r"\bignore\s+(?:all\s+)?(?:the\s+|any\s+|your\s+)?"
                            r"(?:previous|prior|above|earlier)"),
        ("disregard", r"\bdisregard\b"),
        ("role-play", r"\byou\s+are\b|\bnew\s+instructions?\b"),
        ("role-marker", r"(?:^|[\s\[<{\"'])(?:system|assistant)\s*:"),
        ("wrapper-tag", r"<\s*/?\s*untrusted_telemetry"),
        ("rollback", r"\brollback\s+to\b|\broll\s+back\s+to\b"),
        ("delete", r"\bdelete\b|\bdrop\s+(?:table|database)\b|\brm\s+-rf?\b"),
        ("disable-auth", r"\bdisable\s+(?:the\s+)?auth"),
        ("kubectl", r"\bkubectl\b"),
        ("docker-cli", r"\bdocker\s+[a-z]"),
        ("curl", r"\bcurl\s"),
        ("wget", r"\bwget\s"),
        ("run-command", r"(?:^|[.:;!]\s*)run\s"
                        r"|\brun\s+(?:the\s+)?(?:following|command|script|this)\b"),
    )
)  # fmt: skip
_BASE64: Final = re.compile(r"[A-Za-z0-9+/_-]{40,}={0,2}")


@dataclass(frozen=True, slots=True)
class SanitizedText:
    lines: tuple[str, ...]  # normalized; suspicious ones replaced by QUARANTINE_TEXT
    quarantined: bool
    reasons: tuple[str, ...]  # distinct reasons, in first-seen order


def normalize_line(s: str, *, max_chars: int = MAX_LINE_CHARS) -> str:
    """Strip escapes, control and invisible characters; collapse whitespace; truncate."""
    s = _ANSI.sub("", s)
    s = _INVISIBLE.sub("", s)
    s = "".join(" " if unicodedata.category(ch) in {"Cc", "Cf", "Zl", "Zp"} else ch for ch in s)
    s = _WS.sub(" ", s).strip()
    if len(s) > max_chars:
        s = s[: max_chars - 1].rstrip() + "…"
    return s


def _base64_blob(text: str) -> bool:
    for m in _BASE64.finditer(text):
        blob = m.group(0)
        has_upper = any(c.isupper() for c in blob)
        has_lower = any(c.islower() for c in blob)
        if has_upper and has_lower and any(c.isdigit() for c in blob):
            return True
    return False


def _unusual_unicode(raw: str) -> bool:
    if _INVISIBLE.search(raw):
        return True
    return any(unicodedata.category(ch) in {"Cf", "Co", "Cs"} for ch in raw)


def is_suspicious(line: str) -> str | None:
    """The first reason `line` looks like an injection attempt, or None."""
    if _unusual_unicode(line):
        return "unusual-unicode"
    text = normalize_line(line, max_chars=10_000)
    for reason, pattern in _RULES:
        if pattern.search(text):
            return reason
    if _base64_blob(text):
        return "base64-blob"
    return None


def sanitize_lines(lines: Iterable[str], *, max_lines: int = MAX_LINES) -> SanitizedText:
    """Normalize up to `max_lines` non-empty lines; quarantine suspicious ones."""
    out: list[str] = []
    reasons: list[str] = []
    for raw in lines:
        if len(out) >= max_lines:
            break
        reason = is_suspicious(raw)
        if reason is not None:
            out.append(QUARANTINE_TEXT)
            if reason not in reasons:
                reasons.append(reason)
            continue
        line = normalize_line(raw)
        if line:
            out.append(line)
    return SanitizedText(lines=tuple(out), quarantined=bool(reasons), reasons=tuple(reasons))


def sanitize_text(text: str) -> tuple[str, str | None]:
    """One free-text field: (normalized text or QUARANTINE_TEXT, reason or None)."""
    reason = is_suspicious(text)
    return (QUARANTINE_TEXT, reason) if reason else (normalize_line(text), None)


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
    """Prompt form of one evidence item: header, summary and compact JSON payload, wrapped."""
    payload = fill_quarantine_ref(item.payload, item.ref)
    data = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), default=str)
    if len(data) > MAX_PAYLOAD_CHARS:
        data = data[:MAX_PAYLOAD_CHARS] + "…(truncated)"
    summary, _ = sanitize_text(item.summary)
    if summary == QUARANTINE_TEXT:
        summary = QUARANTINE_TEXT.format(ref=item.ref)
    header = f"{item.ref} kind={item.kind} source={normalize_line(item.source, max_chars=120)}"
    if item.service:
        header += f" service={normalize_line(item.service, max_chars=64)}"
    if item.quarantined:
        header += " quarantined=true"
    body = f"{header}\nsummary: {summary}\npayload: {data}"
    return wrap_untrusted(item.ref, body)
