"""Brain login for the verify scripts (Phase 5, D-010).

Credentials come from the environment (`ADMIN_USERNAME`, `ADMIN_PASSWORD`), else from the repo's
`.env` (only those two keys are read; they are never printed). When the brain runs without auth
(`POST /api/auth/login` answers 501, D-045) or no password is configured, requests go out without a
token.
"""

from __future__ import annotations

import functools
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
_KEYS = ("ADMIN_USERNAME", "ADMIN_PASSWORD")
_PLACEHOLDERS = {"", "change-me"}


def _dotenv(path: Path, keys: tuple[str, ...]) -> dict[str, str]:
    """`KEY=value` lines for `keys` only (quotes and trailing ` # comments` removed)."""
    out: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        name, sep, raw = line.strip().removeprefix("export ").partition("=")
        name = name.strip()
        if not sep or name not in keys:
            continue
        value = raw.strip()
        if value[:1] in {'"', "'"} and value.count(value[0]) >= 2:
            value = value[1 : value.index(value[0], 1)]
        else:
            value = value.split(" #", 1)[0].split("\t#", 1)[0].strip()
        out[name] = value
    return out


def credentials() -> tuple[str, str] | None:
    """(username, password), or None when no real password is configured."""
    username = os.environ.get("ADMIN_USERNAME", "").strip()
    password = os.environ.get("ADMIN_PASSWORD", "").strip()
    if not password:
        file = _dotenv(ENV_FILE, _KEYS)
        username = username or file.get("ADMIN_USERNAME", "").strip()
        password = file.get("ADMIN_PASSWORD", "").strip()
    if password in _PLACEHOLDERS:
        return None
    return (username or "admin"), password


@functools.cache
def token(brain: str) -> str | None:
    """A JWT for `brain` (cached per process), or None when the brain does not need one."""
    creds = credentials()
    if creds is None:
        return None
    body = json.dumps({"username": creds[0], "password": creds[1]}).encode()
    request = urllib.request.Request(
        brain + "/api/auth/login",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return str(json.load(resp)["access_token"])
    except urllib.error.HTTPError as exc:
        if exc.code == 501:  # auth disabled on this brain
            return None
        try:
            code = json.load(exc).get("error", {}).get("code", "")
        except (ValueError, AttributeError):
            code = ""
        raise RuntimeError(
            f"brain login failed: HTTP {exc.code} {code} (check ADMIN_USERNAME/ADMIN_PASSWORD)"
        ) from None


def headers(brain: str) -> dict[str, str]:
    jwt = token(brain)
    return {"Authorization": f"Bearer {jwt}"} if jwt else {}


def get_json(brain: str, path: str, timeout: float = 10) -> Any:
    """GET `brain + path` with the bearer token; HTTPError propagates (callers check codes)."""
    request = urllib.request.Request(brain + path, headers=headers(brain))
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        return json.load(resp)


def ws_url(url: str, brain: str) -> str:
    """`url` with `?token=<JWT>` when the brain needs one."""
    jwt = token(brain)
    if not jwt:
        return url
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}token={urllib.parse.quote(jwt, safe='')}"
