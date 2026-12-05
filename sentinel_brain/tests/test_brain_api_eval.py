"""Phase 10 GET /api/eval/latest: serves eval/results/latest.json in the API.md shape (viewer)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from sentinel_brain.api.auth import User, issue_token
from sentinel_brain.api.errors import install_error_handlers
from sentinel_brain.api.evaluation import parse_latest
from sentinel_brain.api.evaluation import router as eval_router
from sentinel_brain.settings import DEFAULT_EVAL_RESULTS_PATH, BrainSettings
from sentinel_brain.tests.brain_api_support import make_state

JWT_SECRET = "unit-test-jwt-secret-0123456789abcdef"  # noqa: S105 - test fixture
PASSWORD = "unit-test-password"  # noqa: S105 - test fixture

LATEST: dict[str, Any] = {
    "run_id": "EVAL-20261205-140000",
    "started_at": "2026-12-05T12:00:00Z",
    "finished_at": "2026-12-05T14:00:00Z",
    "status": "completed",
    "modes": ["ai", "rules_only"],
    "notes": ["ai: LLM status 'disabled'"],
    "scenarios": [
        {
            "scenario": "S1",
            "mode": "ai",
            "runs": 1,
            "passed": 1,
            "metrics": {"top1": 1.0, "category": 1.0, "mttd_s": 41.0, "auto_resolved": True},
        }
    ],
    "summary": {"ai": {"top1": 1.0, "false_positive_incidents": 0, "avg_tokens": 0.0}},
    "runs": [{"scenario": "S1", "timeline": ["large raw records stay in the file"]}],
}


def make_app(results_dir: Path, *, auth: bool = False) -> FastAPI:
    state = make_state()
    state.settings = replace(state.settings, eval_results_path=results_dir)
    if auth:
        state.settings = replace(state.settings, jwt_secret=JWT_SECRET, admin_password=PASSWORD)
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(eval_router)
    app.state.sentinel = state
    return app


async def get(app: FastAPI, token: str | None = None) -> httpx.Response:
    headers = {"Authorization": f"Bearer {token}"} if token else None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://brain", headers=headers
    ) as c:
        return await c.get("/api/eval/latest")


async def test_before_the_first_run_is_null(tmp_path: Path) -> None:
    # A normal state, not an error: the dashboard shows "no run yet" without a 404 in the console.
    resp = await get(make_app(tmp_path / "missing"))
    assert resp.status_code == 200
    assert resp.json() is None


async def test_serves_latest_in_the_api_shape_without_raw_runs(tmp_path: Path) -> None:
    (tmp_path / "latest.json").write_text(json.dumps(LATEST), encoding="utf-8")
    resp = await get(make_app(tmp_path))
    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] == "EVAL-20261205-140000"
    assert body["modes"] == ["ai", "rules_only"]
    assert body["scenarios"] == LATEST["scenarios"]
    assert body["summary"] == LATEST["summary"]
    assert body["status"] == "completed" and body["notes"] == LATEST["notes"]  # extras pass
    assert "runs" not in body


@pytest.mark.parametrize(
    "content",
    ["{not json", "[1, 2]", json.dumps({"run_id": "EVAL-x", "modes": "ai"})],
)
async def test_malformed_results_are_503(tmp_path: Path, content: str) -> None:
    (tmp_path / "latest.json").write_text(content, encoding="utf-8")
    resp = await get(make_app(tmp_path))
    assert resp.status_code == 503
    err = resp.json()["error"]
    assert err["code"] == "dependency_unavailable" and err["details"]["component"] == "eval"


async def test_unreadable_results_are_503(tmp_path: Path) -> None:
    (tmp_path / "latest.json").mkdir()  # a directory where the file should be
    resp = await get(make_app(tmp_path))
    assert resp.status_code == 503


async def test_viewer_may_read_anonymous_may_not(tmp_path: Path) -> None:
    (tmp_path / "latest.json").write_text(json.dumps(LATEST), encoding="utf-8")
    app = make_app(tmp_path, auth=True)
    assert (await get(app)).status_code == 401
    token = issue_token(app.state.sentinel.settings, User("vera", "viewer"))
    assert (await get(app, token)).status_code == 200


def test_parse_latest_accepts_a_running_file_without_finished_at() -> None:
    doc = {**LATEST, "finished_at": None, "status": "running"}
    assert parse_latest(json.dumps(doc)).finished_at is None


def test_settings_default_and_env_override() -> None:
    assert DEFAULT_EVAL_RESULTS_PATH.parts[-2:] == ("eval", "results")
    env = {"EVAL_RESULTS_PATH": "/srv/eval"}
    assert BrainSettings.from_env(env).eval_results_path == Path("/srv/eval")
    assert BrainSettings.from_env({}).eval_results_path == DEFAULT_EVAL_RESULTS_PATH
