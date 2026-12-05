"""HTTP access to the brain for the evaluation harness.

Login reuses `scripts/_auth.py` (credentials from the environment or `.env`; the token is never
printed). A 401 mid-run (token expired) triggers one fresh login and a retry.
"""

from __future__ import annotations

import importlib.util
import json
import urllib.error
import urllib.request
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol

REPO_ROOT = Path(__file__).resolve().parent.parent
AUTH_HELPER = REPO_ROOT / "scripts" / "_auth.py"
DEFAULT_BRAIN = "http://127.0.0.1:8000"


class BrainError(RuntimeError):
    """A non-2xx answer from the brain (`status` + the documented error `code`)."""

    def __init__(self, method: str, path: str, status: int, code: str) -> None:
        super().__init__(f"{method} {path}: HTTP {status} {code}".rstrip())
        self.status = status
        self.code = code


class Brain(Protocol):
    """What the runner needs from the brain (the tests use an in-memory fake)."""

    def get(self, path: str) -> Any: ...

    def send(self, method: str, path: str, body: dict[str, Any]) -> Any: ...


def get_optional(brain: Brain, path: str) -> Any | None:
    """GET, or None when the endpoint does not exist on this brain (404 / 501)."""
    try:
        return brain.get(path)
    except BrainError as exc:
        if exc.status in (404, 405, 501):
            return None
        raise


def _load_auth() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sentinel_scripts_auth", AUTH_HELPER)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {AUTH_HELPER}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _error_code(exc: urllib.error.HTTPError) -> str:
    try:
        body = json.load(exc)
    except (ValueError, OSError):
        return ""
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            return str(err.get("code", ""))
    return ""


class HttpBrain:
    """urllib client with the bearer token from `scripts/_auth.py`."""

    def __init__(self, base: str = DEFAULT_BRAIN, timeout_s: float = 30) -> None:
        self.base = base.rstrip("/")
        self.timeout_s = timeout_s
        self._auth = _load_auth()

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = self._auth.headers(self.base)
        return headers

    def _call(self, method: str, path: str, body: dict[str, Any] | None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        for attempt in (1, 2):
            headers = {"Accept": "application/json", **self._headers()}
            if data is not None:
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(  # noqa: S310 - fixed http(s) brain URL
                self.base + path, data=data, headers=headers, method=method
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:  # noqa: S310
                    raw = resp.read()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and attempt == 1:
                    self._auth.token.cache_clear()  # expired token: log in again once
                    continue
                raise BrainError(method, path, exc.code, _error_code(exc)) from None
        raise BrainError(method, path, 401, "unauthenticated")

    def get(self, path: str) -> Any:
        return self._call("GET", path, None)

    def send(self, method: str, path: str, body: dict[str, Any]) -> Any:
        return self._call(method, path, body)
