"""Executor error types.

`Refusal`s are raised before anything changes and become 4xx responses (not recorded in the
ledger). `ActionFailed` is an execution failure: HTTP 200 with `status: "failed"`, recorded.
"""

from __future__ import annotations

from typing import Any


class ExecutorError(Exception):
    """Base class; `message` is safe to return to the caller."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class Refusal(ExecutorError):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.details: dict[str, Any] = details or {}


class UnmanagedTarget(Refusal):
    """The target container lacks `sentinel.managed=true` (blast-radius guard)."""

    status_code = 403
    code = "unmanaged_target"


class ActionRefused(Refusal):
    """The action is valid but not allowed in the current state (replica cap, memory cap ...)."""

    status_code = 422
    code = "validation_error"


class ActionFailed(ExecutorError):
    """Execution failed; `result` holds whatever partial result is useful to the caller."""

    def __init__(self, message: str, result: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.result: dict[str, Any] = result or {}


class DockerError(ActionFailed):
    """The Docker Engine API failed or returned something unusable."""
