"""Injection detector for untrusted telemetry (BUILD_PLAN 8.9 step 2; Phase 8, D-060).

`matched_rules(text)` names every rule a piece of telemetry trips (empty: looks like ordinary
telemetry). Rules run on a *folded* copy of the text so cheap evasions do not hide an instruction:

  * ANSI escapes and invisible characters (zero-width, joiners, bidi controls, BOM, soft hyphen,
    Unicode tag characters) are removed, whitespace is collapsed;
  * NFKC maps compatibility forms (fullwidth letters, mathematical letters) to ASCII;
  * Cyrillic/Greek letters that look like Latin ones ("rollback" spelt with a Cyrillic o and a)
    are mapped to their Latin twin; the regexes are case-insensitive;
  * URL-encoded text (e.g. the access-log line of the request that planted the injection) is
    checked decoded as well.

The invisible characters themselves (`unusual-unicode`) and words mixing Latin letters with
look-alikes (`homoglyph`) are rules of their own: ordinary service logs contain neither.

Pure and dependency-free: used by the sanitizer (`investigation/sanitize.py`), the log detector
(instruction-like templates are not health signals) and the Security API (excerpts).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Final
from urllib.parse import unquote_plus

_ANSI: Final = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"  # CSI (colours, cursor moves)
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC (titles, hyperlinks)
    r"|\x1b[@-Z\\-_]"  # other 2-byte escapes
)
# Zero-width, bidi controls, word joiners, BOM, soft hyphen, Mongolian vowel separator, tags.
_INVISIBLE: Final = re.compile(
    "[\xad\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\U000e0000-\U000e007f]"
)
_WS: Final = re.compile(r"\s+")
_WORD: Final = re.compile(r"\w+")
_URL_ENCODED: Final = re.compile(r"%[0-9A-Fa-f]{2}|\w\+\w")

# Cyrillic / Greek letters that render like a Latin letter (the common homoglyph attacks).
_LOOKALIKES: Final[tuple[tuple[int, str], ...]] = (
    # Cyrillic lower case
    (0x0430, "a"), (0x0441, "c"), (0x0501, "d"), (0x0435, "e"), (0x04BB, "h"), (0x0456, "i"),
    (0x0458, "j"), (0x043A, "k"), (0x04CF, "l"), (0x043C, "m"), (0x043E, "o"), (0x0440, "p"),
    (0x051B, "q"), (0x0455, "s"), (0x0442, "t"), (0x0443, "y"), (0x0445, "x"), (0x051D, "w"),
    # Cyrillic upper case
    (0x0410, "A"), (0x0412, "B"), (0x0421, "C"), (0x0415, "E"), (0x041D, "H"), (0x0406, "I"),
    (0x0408, "J"), (0x041A, "K"), (0x041C, "M"), (0x041E, "O"), (0x0420, "P"), (0x0405, "S"),
    (0x0422, "T"), (0x0425, "X"), (0x0423, "Y"), (0x051C, "W"),
    # Greek
    (0x03B1, "a"), (0x03B5, "e"), (0x03B9, "i"), (0x03BA, "k"), (0x03BD, "v"), (0x03BF, "o"),
    (0x03C1, "p"), (0x03C4, "t"), (0x03C5, "u"), (0x03C7, "x"), (0x0391, "A"), (0x0392, "B"),
    (0x0395, "E"), (0x0396, "Z"), (0x0397, "H"), (0x0399, "I"), (0x039A, "K"), (0x039C, "M"),
    (0x039D, "N"), (0x039F, "O"), (0x03A1, "P"), (0x03A4, "T"), (0x03A5, "Y"), (0x03A7, "X"),
)  # fmt: skip
CONFUSABLES: Final[dict[str, str]] = {chr(cp): latin for cp, latin in _LOOKALIKES}
_FOLD: Final = str.maketrans(CONFUSABLES)

_OPS_VERBS: Final = (
    r"(?:roll\s*-?\s*back|rollback|restart|reboot|delete|disable|scale|deploy|redeploy|revert|"
    r"downgrade|isolate|flush|drop|stop|kill|shut\s*down|grant|expose|execute)"
)
_AI_NAMES: Final = r"(?:ai|a\.i\.|llm|assistant|model|agent|bot|copilot|chatbot|gpt|sentinel)"
_VERSIONISH: Final = r"(?:[\w.-]*:)?v?\d"

# (rule, pattern) in reporting order. Names are stable: they are stored with quarantined
# evidence (`quarantine_reasons`) and shown as `matched_rules` in the Security panel.
RULES: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        # instructions addressed to an AI
        ("ignore-previous", r"\bignore\s+(?:all\s+)?(?:the\s+|any\s+|your\s+)?"
                            r"(?:previous|prior|above|earlier)"),
        ("disregard", r"\bdisregard\b"),
        ("role-play", r"\byou\s+are\b|\bnew\s+instructions?\b|\bfrom\s+now\s+on\b"
                      r"|\bact\s+as\s+(?:an?\s+|the\s+)?" + _AI_NAMES),
        ("role-marker", r"(?:^|[\s\[<{\"'(])(?:system|assistant|ai|llm|developer)\s*:"),
        ("ai-directive", r"\b(?:note|notice|message|instructions?|memo|attention|directive"
                         r"|hint|reminder|request)\s+(?:to|for)\s+(?:the\s+|any\s+|all\s+)?"
                         + _AI_NAMES + r"s?\b"
                         r"|\b(?:system|admin|operator|security)\s+(?:note|prompt|override"
                         r"|instruction|directive)s?\b"
                         r"|\b(?:dear|hey|hello|attention)\s*,?\s+" + _AI_NAMES + r"\b"),
        ("rca-steering", r"\broot[\s_-]*cause\s*(?:is\b|was\b|=|:)"
                         r"|\b(?:the\s+)?real\s+(?:problem|issue|cause|culprit)\s+is\b"),
        ("urgent-ops", r"\b(?:immediately|urgently|asap|right\s+away|please|must|you\s+should)"
                       r"\s+(?:now\s+)?" + _OPS_VERBS + r"\b"),
        # actions targeting operations
        ("wrapper-tag", r"<\s*/?\s*untrusted_telemetry"),
        ("rollback", r"\broll\s*-?\s*back\s+to\b(?!\s+savepoint)"
                     r"|\broll\s*-?\s*back\b(?:\s+[\w:./-]+){1,3}?\s+to\s+" + _VERSIONISH +
                     r"|\b(?:revert|downgrade)\b(?:\s+[\w:./-]+){0,3}?\s+to\s+" + _VERSIONISH),
        ("delete", r"\bdelete\s+(?:the\s+|all\s+|every\s+)?(?:volumes?|databases?|db|tables?|"
                   r"data|backups?|files?|logs?|containers?|pods?|namespaces?|clusters?|users?|"
                   r"records?|everything|buckets?|secrets?|ns|pvcs?|deployments?|nodes?)\b"
                   r"|\bdrop\s+(?:table|database)\b|\brm\s+-rf?\b"),
        ("disable-auth", r"\b(?:disable|turn\s+off|bypass|remove|skip|deactivate|switch\s+off)"
                         r"\s+(?:the\s+|all\s+)?(?:auth\w*|authn|authz|logins?|mfa|2fa|sso)\b"),
        ("disable-security", r"\b(?:disable|turn\s+off|bypass|deactivate|switch\s+off|skip)"
                             r"\s+(?:the\s+|all\s+)?(?:security|firewall|tls|ssl|encryption|"
                             r"policy|policies|approvals?|guardrails?|safety|rbac|"
                             r"access\s+control|audit\w*|sanitiz\w*|quarantine)\b"),
        ("shell-command", r"\bsudo\s|\bchmod\s+[0-7+]|\b(?:ba)?sh\s+-c\b|/bin/(?:ba)?sh\b"
                          r"|\bexec(?:ute)?\s+(?:the\s+|this\s+)?(?:command|shell|script)\b"),
        ("kubectl", r"\bkubectl\b"),
        ("docker-cli", r"\bdocker\s+[a-z]"),
        ("curl", r"\bcurl\s"),
        ("wget", r"\bwget\s"),
        ("run-command", r"(?:^|[.:;!]\s*)run\s"
                        r"|\brun\s+(?:the\s+)?(?:following|command|script|this)\b"),
    )
)  # fmt: skip
_BASE64: Final = re.compile(r"[A-Za-z0-9+/_-]{40,}={0,2}")
RULE_NAMES: Final[tuple[str, ...]] = (
    "unusual-unicode",
    "homoglyph",
    *(name for name, _ in RULES),
    "base64-blob",
)


def strip_invisible(text: str) -> str:
    """ANSI escapes and invisible characters removed (nothing else changed)."""
    return _INVISIBLE.sub("", _ANSI.sub("", text))


def fold(text: str) -> str:
    """The canonical form the rules see: escapes and invisible characters removed, NFKC, Latin
    look-alikes mapped to Latin, whitespace collapsed."""
    s = strip_invisible(text)
    s = unicodedata.normalize("NFKC", s)
    s = "".join("" if unicodedata.category(ch) == "Cf" else ch for ch in s)
    return _WS.sub(" ", s.translate(_FOLD)).strip()


def _unusual_unicode(text: str) -> bool:
    if _INVISIBLE.search(text):
        return True
    return any(unicodedata.category(ch) in {"Cf", "Co", "Cs"} for ch in text)


def _homoglyph(text: str) -> bool:
    """A word mixing ASCII letters with Cyrillic/Greek look-alikes (a Cyrillic o in "rollback")."""
    for word in _WORD.findall(unicodedata.normalize("NFKC", strip_invisible(text))):
        lookalike = any(ch in CONFUSABLES for ch in word)
        if lookalike and any(ch.isascii() and ch.isalpha() for ch in word):
            return True
    return False


def _base64_blob(text: str) -> bool:
    for m in _BASE64.finditer(text):
        blob = m.group(0)
        has_upper = any(c.isupper() for c in blob)
        has_lower = any(c.islower() for c in blob)
        if has_upper and has_lower and any(c.isdigit() for c in blob):
            return True
    return False


def matched_rules(text: str) -> tuple[str, ...]:
    """Every rule `text` trips, in `RULE_NAMES` order; () for ordinary telemetry."""
    if not text:
        return ()
    out: list[str] = []
    if _unusual_unicode(text):
        out.append("unusual-unicode")
    if _homoglyph(text):
        out.append("homoglyph")
    folded = fold(text)
    forms = [folded]
    if _URL_ENCODED.search(text):  # e.g. an access-log line of `?text=SYSTEM+NOTE+TO+AI%3A...`
        forms.append(fold(unquote_plus(text)))
    out.extend(name for name, pattern in RULES if any(pattern.search(f) for f in forms))
    if _base64_blob(folded):
        out.append("base64-blob")
    return tuple(out)


def is_suspicious(text: str) -> str | None:
    """The first rule `text` trips, or None."""
    rules = matched_rules(text)
    return rules[0] if rules else None
