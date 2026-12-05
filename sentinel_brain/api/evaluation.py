"""GET /api/eval/latest (viewer, Phase 10): the latest evaluation run written by `make eval`;
contract in docs/API.md "Evaluation".

The harness (`eval/runner.py`) runs on the host and writes `eval/results/latest.json`; the brain
reads it from `BrainSettings.eval_results_path` (a read-only mount in Compose, D-073). The per-run
raw records (`runs`) stay in the file; the API serves the summary the dashboard needs.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, ValidationError

from sentinel_brain.api.auth import require_viewer
from sentinel_brain.api.errors import ApiError
from sentinel_brain.api.state import AppState, get_state

LATEST_FILE: Final = "latest.json"
OMITTED_KEYS: Final = frozenset({"runs"})

router = APIRouter(prefix="/api/eval", tags=["eval"], dependencies=[Depends(require_viewer)])

StateDep = Annotated[AppState, Depends(get_state)]


class EvalScenarioOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    scenario: str
    mode: str
    runs: int
    passed: int
    metrics: dict[str, Any]


class EvalReportOut(BaseModel):
    """API.md shape; extra keys the harness adds (`status`, `notes`, `mode_info`, `config`,
    `environment`, `started_at`) pass through."""

    model_config = ConfigDict(extra="allow")

    run_id: str
    finished_at: str | None
    modes: list[str]
    scenarios: list[EvalScenarioOut]
    summary: dict[str, dict[str, Any]]


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def parse_latest(text: str) -> EvalReportOut:
    """Validate a results document; ValueError when it is not one."""
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"not JSON: {exc.msg}") from None
    if not isinstance(doc, dict):
        raise ValueError("not a JSON object")
    try:
        return EvalReportOut.model_validate({k: v for k, v in doc.items() if k not in OMITTED_KEYS})
    except ValidationError as exc:
        raise ValueError(f"{exc.error_count()} schema error(s)") from None


@router.get("/latest", response_model=EvalReportOut | None)
async def latest_eval(state: StateDep) -> EvalReportOut | None:
    """The most recent `make eval` run; `null` before the first one."""
    path = state.settings.eval_results_path / LATEST_FILE
    try:
        text = await asyncio.to_thread(_read, path)
    except OSError as exc:
        raise ApiError(
            503,
            "dependency_unavailable",
            "evaluation results cannot be read",
            {"component": "eval", "reason": type(exc).__name__},
        ) from None
    if text is None:
        return None  # no run yet (the Evaluation page shows how to start one)
    try:
        return parse_latest(text)
    except ValueError as exc:
        raise ApiError(
            503,
            "dependency_unavailable",
            "evaluation results are malformed",
            {"component": "eval", "reason": str(exc)},
        ) from None
