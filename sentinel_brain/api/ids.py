"""Public ids (docs/API.md conventions): integer primary keys shown as `INC-0004`, `AN-0012`, ..."""

from __future__ import annotations

import re
from typing import Final

from sentinel_brain.api.errors import ApiError

ID_WIDTH: Final = 4
# More digits than any real row id; keeps garbage like "INC-99999999999999999999" out of the DB.
_MAX_DIGITS: Final = 18
_ID_RE: Final = re.compile(rf"^(?:([A-Za-z]+)-)?(\d{{1,{_MAX_DIGITS}}})$")


def format_id(prefix: str, n: int) -> str:
    """`format_id("INC", 4) == "INC-0004"`; at least four digits, more once n > 9999."""
    return f"{prefix}-{n:0{ID_WIDTH}d}"


def parse_id(prefix: str, raw: str) -> int:
    """`"INC-0004"`, `"inc-4"` or `"4"` -> 4. ApiError 404 `not_found` for anything else
    (wrong prefix, zero, non-digits)."""
    match = _ID_RE.fullmatch(raw.strip())
    if match is not None:
        given, digits = match.groups()
        n = int(digits)
        if (given is None or given.upper() == prefix.upper()) and n > 0:
            return n
    raise ApiError(404, "not_found", f"unknown id {raw!r}", {"id": raw})
