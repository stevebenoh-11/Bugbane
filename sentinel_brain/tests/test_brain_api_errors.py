"""The documented error envelope: {"error": {"code", "message", "details"}} on every non-2xx."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from sentinel_brain.api.errors import ApiError, install_error_handlers
from sentinel_brain.tests.brain_api_support import make_app, make_state


class _Body(BaseModel):
    name: str
    count: int


def _app() -> FastAPI:
    app = make_app(make_state())

    @app.get("/t/items/{n}")
    async def get_item(n: int) -> dict[str, int]:
        return {"n": n}

    @app.post("/t/body")
    async def post_body(body: _Body) -> dict[str, str]:
        return {"name": body.name}

    @app.get("/t/api-error")
    async def api_error() -> None:
        raise ApiError(403, "policy_denied", "rollback target v0.1 is not known-good", {"v": "0.1"})

    @app.get("/t/conflict")
    async def conflict() -> None:
        raise HTTPException(status_code=409, detail="already there")

    @app.get("/t/boom")
    async def boom() -> None:
        raise RuntimeError("secret internals")

    return app


@pytest.fixture
def client() -> TestClient:
    return TestClient(_app(), raise_server_exceptions=False)


def _envelope(resp: Any, status: int, code: str) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    body: dict[str, Any] = resp.json()
    assert set(body) == {"error"}
    err: dict[str, Any] = body["error"]
    assert set(err) == {"code", "message", "details"}
    assert err["code"] == code
    assert isinstance(err["message"], str) and err["message"]
    assert isinstance(err["details"], dict)
    return err


def test_unknown_route_is_not_found(client: TestClient) -> None:
    _envelope(client.get("/api/nope"), 404, "not_found")


def test_wrong_method_is_bad_request(client: TestClient) -> None:
    resp = client.post("/api/services")
    _envelope(resp, 405, "bad_request")
    assert resp.headers.get("allow") == "GET"


def test_api_error(client: TestClient) -> None:
    err = _envelope(client.get("/t/api-error"), 403, "policy_denied")
    assert err["message"] == "rollback target v0.1 is not known-good"
    assert err["details"] == {"v": "0.1"}


def test_http_exception_maps_status_to_code(client: TestClient) -> None:
    err = _envelope(client.get("/t/conflict"), 409, "conflict")
    assert err["message"] == "already there"


def test_path_validation_error(client: TestClient) -> None:
    err = _envelope(client.get("/t/items/abc"), 422, "validation_error")
    errors = err["details"]["errors"]
    assert len(errors) == 1
    assert errors[0]["loc"] == ["path", "n"]
    assert set(errors[0]) == {"loc", "msg", "type"}


def test_body_validation_error_is_json_safe(client: TestClient) -> None:
    resp = client.post("/t/body", json={"count": "many"})
    err = _envelope(resp, 422, "validation_error")
    locs = sorted(tuple(e["loc"]) for e in err["details"]["errors"])
    assert locs == [("body", "count"), ("body", "name")]
    json.dumps(err)  # nothing exotic leaked into the payload


def test_invalid_json_body(client: TestClient) -> None:
    resp = client.post(
        "/t/body", content=b"{not json", headers={"content-type": "application/json"}
    )
    _envelope(resp, 422, "validation_error")


def test_unhandled_exception_is_internal_error_without_leaking(client: TestClient) -> None:
    resp = client.get("/t/boom")
    _envelope(resp, 500, "internal_error")
    assert "secret" not in resp.text


def test_install_on_bare_app() -> None:
    app = FastAPI()
    install_error_handlers(app)
    _envelope(TestClient(app).get("/missing"), 404, "not_found")
