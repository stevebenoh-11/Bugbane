"""GET /api/health Phase 4 fields: `components.llm` and top-level `degraded_mode`."""

from __future__ import annotations

from collections.abc import Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sentinel_brain.api.health import router as health_router
from sentinel_brain.tests.brain_api_support import make_state


def _health(
    llm_status: Callable[[], str] | None, degraded: Callable[[], bool] | None
) -> dict[str, object]:
    state = make_state()
    state.llm_status = llm_status
    state.degraded_mode = degraded
    app = FastAPI()
    app.include_router(health_router)
    app.state.sentinel = state
    with TestClient(app) as client:
        body: dict[str, object] = client.get("/api/health").json()
    return body


def _boom() -> str:
    raise RuntimeError("gateway gone")


@pytest.mark.parametrize(
    ("llm", "component", "status"),
    [
        (None, "unknown", "ok"),
        (lambda: "ok", "ok", "ok"),
        (lambda: "disabled", "disabled", "ok"),
        (lambda: "degraded", "degraded", "degraded"),
        (lambda: "weird", "unknown", "ok"),
        (_boom, "unknown", "ok"),
    ],
)
def test_llm_component(llm: Callable[[], str] | None, component: str, status: str) -> None:
    body = _health(llm, None)
    components = body["components"]
    assert isinstance(components, dict)
    assert components["llm"] == component
    assert body["status"] == status
    assert body["degraded_mode"] is False


def test_degraded_mode_is_read_live() -> None:
    flag = {"on": True}
    body = _health(lambda: "degraded", lambda: flag["on"])
    assert body["degraded_mode"] is True
    flag["on"] = False
    assert _health(lambda: "ok", lambda: flag["on"])["degraded_mode"] is False


def test_degraded_mode_callback_failure_is_false() -> None:
    def broken() -> bool:
        raise RuntimeError("x")

    assert _health(None, broken)["degraded_mode"] is False
