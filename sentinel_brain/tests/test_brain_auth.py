"""Phase 5 auth (D-010, D-045): login, JWT roles on every router, `/ws?token=`, rate limit."""

from __future__ import annotations

import time
from dataclasses import replace

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from sentinel_brain.api.anomalies import router as anomalies_router
from sentinel_brain.api.approvals import router as approvals_router
from sentinel_brain.api.auth import (
    BAD_CREDENTIALS,
    LoginRateLimiter,
    User,
    check_credentials,
    decode_token,
    issue_token,
)
from sentinel_brain.api.auth import router as auth_router
from sentinel_brain.api.errors import install_error_handlers
from sentinel_brain.api.graph import router as graph_router
from sentinel_brain.api.health import router as health_router
from sentinel_brain.api.incidents import router as incidents_router
from sentinel_brain.api.services import router as services_router
from sentinel_brain.api.settings import router as settings_router
from sentinel_brain.api.ws import router as ws_router
from sentinel_brain.settings import BrainSettings
from sentinel_brain.tests.brain_api_support import T0, make_state, record

SECRET = "unit-test-jwt-secret-0123456789abcdef"  # noqa: S105 - test fixture
PASSWORD = "correct horse battery"  # noqa: S105 - test fixture


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def auth_settings(**kw: object) -> BrainSettings:
    base = make_state().settings
    return replace(base, jwt_secret=SECRET, admin_password=PASSWORD, **kw)  # type: ignore[arg-type]


def make_app(settings: BrainSettings | None = None) -> FastAPI:
    state = make_state()
    state.settings = settings or auth_settings()
    record(state.store, T0)
    app = FastAPI()
    install_error_handlers(app)
    for router in (
        health_router,
        auth_router,
        services_router,
        graph_router,
        anomalies_router,
        incidents_router,
        approvals_router,
        settings_router,
        ws_router,
    ):
        app.include_router(router)
    app.state.sentinel = state
    return app


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def token_for(role: str, settings: BrainSettings | None = None) -> str:
    return issue_token(settings or auth_settings(), User("bob", role))  # type: ignore[arg-type]


PROTECTED_GETS = (
    "/api/services",
    "/api/services/orders/metrics",
    "/api/graph",
    "/api/anomalies",
    "/api/incidents",
    "/api/incidents/INC-0001",
    "/api/incidents/INC-0001/trace",
    "/api/approvals",
    "/api/settings/autonomy",
)


# ---- login -------------------------------------------------------------------------------------


def test_login_returns_a_signed_jwt() -> None:
    settings = auth_settings(token_ttl_s=3600)
    client = TestClient(make_app(settings))
    before = int(time.time())
    r = client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"access_token", "token_type", "expires_in", "user"}
    assert body["token_type"] == "bearer"  # noqa: S105 - not a secret
    assert body["expires_in"] == 3600
    assert body["user"] == {"username": "admin", "role": "admin"}
    claims = jwt.decode(body["access_token"], SECRET, algorithms=["HS256"])
    assert set(claims) == {"sub", "role", "iat", "exp"}
    assert (claims["sub"], claims["role"]) == ("admin", "admin")
    assert claims["exp"] - claims["iat"] == 3600 and claims["iat"] >= before
    assert jwt.get_unverified_header(body["access_token"])["alg"] == "HS256"
    # the token opens a protected route
    assert client.get("/api/services", headers=bearer(body["access_token"])).status_code == 200


def test_bad_password_and_unknown_user_get_the_same_401() -> None:
    client = TestClient(make_app())
    wrong_pw = client.post("/api/auth/login", json={"username": "admin", "password": "nope"})
    unknown = client.post("/api/auth/login", json={"username": "eve", "password": PASSWORD})
    for r in (wrong_pw, unknown):
        assert r.status_code == 401
        assert r.json() == {
            "error": {"code": "unauthenticated", "message": BAD_CREDENTIALS, "details": {}}
        }
        assert r.headers["www-authenticate"] == "Bearer"


def test_login_validates_the_body() -> None:
    client = TestClient(make_app())
    r = client.post("/api/auth/login", json={"username": "admin"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"


def test_login_is_rate_limited_per_client_ip() -> None:
    app = make_app()
    clock = Clock()
    app.state.login_limiter = LoginRateLimiter(max_failures=5, window_s=60, clock=clock)
    client = TestClient(app)
    bad = {"username": "admin", "password": "wrong"}
    good = {"username": "admin", "password": PASSWORD}
    for _ in range(5):
        assert client.post("/api/auth/login", json=bad).status_code == 401
    r = client.post("/api/auth/login", json=good)  # blocked even with the right password
    assert r.status_code == 429
    assert r.json()["error"]["code"] == "rate_limited"
    assert r.headers["retry-after"] == "60"
    clock.now += 30
    assert client.post("/api/auth/login", json=good).headers["retry-after"] == "30"
    clock.now += 31  # the oldest failures left the window
    assert client.post("/api/auth/login", json=good).status_code == 200


def test_rate_limiter_success_clears_and_clients_are_independent() -> None:
    clock = Clock()
    limiter = LoginRateLimiter(max_failures=2, window_s=10, clock=clock, max_clients=4)
    limiter.failure("a")
    limiter.failure("a")
    assert limiter.retry_after("a") == 10
    assert limiter.retry_after("b") is None
    limiter.success("a")
    assert limiter.retry_after("a") is None
    for i in range(10):  # bounded memory
        limiter.failure(f"c{i}")
        clock.now += 0.1
    assert len(limiter._failures) <= 4


def test_login_when_auth_is_disabled_is_501_and_everything_is_open() -> None:
    settings = replace(auth_settings(), jwt_secret=None)
    assert not settings.auth_enabled
    client = TestClient(make_app(settings))
    r = client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
    assert r.status_code == 501 and r.json()["error"]["code"] == "not_implemented"
    assert client.get("/api/services").status_code == 200
    assert client.get("/api/graph", headers=bearer("garbage")).status_code == 200


def test_check_credentials() -> None:
    s = auth_settings()
    assert check_credentials(s, "admin", PASSWORD) == User("admin", "admin")
    assert check_credentials(s, "admin", PASSWORD + "x") is None
    assert check_credentials(s, "Admin", PASSWORD) is None
    assert check_credentials(replace(s, admin_password=None), "admin", "") is None


# ---- protected routes --------------------------------------------------------------------------


@pytest.mark.parametrize("path", PROTECTED_GETS)
def test_protected_routes_need_a_token(path: str) -> None:
    client = TestClient(make_app())
    r = client.get(path)
    assert r.status_code == 401, path
    assert r.json()["error"]["code"] == "unauthenticated"
    assert r.json()["error"]["message"] == "missing bearer token"
    r = client.get(path, headers=bearer("not.a.jwt"))
    assert r.status_code == 401 and r.json()["error"]["message"] == "invalid or expired token"


@pytest.mark.parametrize("path", PROTECTED_GETS)
def test_viewer_token_passes_auth(path: str) -> None:
    client = TestClient(make_app())
    r = client.get(path, headers=bearer(token_for("viewer")))
    # past auth: 200, or 503 for routes whose component is not wired in this app
    assert r.status_code in (200, 503), (path, r.json())


def test_health_stays_public() -> None:
    client = TestClient(make_app())
    assert client.get("/api/health").status_code == 200


def test_bad_tokens_are_rejected() -> None:
    settings = auth_settings()
    client = TestClient(make_app(settings))
    now = int(time.time())
    expired = jwt.encode(
        {"sub": "bob", "role": "admin", "iat": now - 7200, "exp": now - 3600}, SECRET, "HS256"
    )
    other_secret = jwt.encode(
        {"sub": "bob", "role": "admin", "iat": now, "exp": now + 60}, "x" * 40, "HS256"
    )
    bad_role = jwt.encode(
        {"sub": "bob", "role": "root", "iat": now, "exp": now + 60}, SECRET, "HS256"
    )
    no_exp = jwt.encode({"sub": "bob", "role": "admin", "iat": now}, SECRET, "HS256")
    unsigned = jwt.encode(
        {"sub": "bob", "role": "admin", "iat": now, "exp": now + 60}, None, "none"
    )
    for token in (expired, other_secret, bad_role, no_exp, unsigned):
        assert decode_token(settings, token) is None
        r = client.get("/api/services", headers=bearer(token))
        assert r.status_code == 401
    basic = client.get("/api/services", headers={"Authorization": "Basic YWRtaW46eA=="})
    assert basic.status_code == 401


def test_roles_are_ordered() -> None:
    client = TestClient(make_app())
    body = {"decision": "approve", "reason": "looks right"}
    viewer = client.post("/api/approvals/APR-0001", json=body, headers=bearer(token_for("viewer")))
    assert viewer.status_code == 403
    assert viewer.json()["error"]["code"] == "forbidden"
    assert viewer.json()["error"]["details"] == {"required_role": "operator", "role": "viewer"}
    # operator passes the role check (then 503: remediation not wired in this app)
    operator = client.post(
        "/api/approvals/APR-0001", json=body, headers=bearer(token_for("operator"))
    )
    assert operator.status_code == 503
    put = {"mode": "suggest"}
    r = client.put("/api/settings/autonomy", json=put, headers=bearer(token_for("operator")))
    assert r.status_code == 403
    r = client.put("/api/settings/autonomy", json=put, headers=bearer(token_for("admin")))
    assert r.status_code == 503


# ---- WebSocket ---------------------------------------------------------------------------------


@pytest.mark.parametrize("query", ["", "?token=", "?token=garbage"])
def test_ws_rejects_missing_or_bad_token(query: str) -> None:
    app = make_app()
    bus = app.state.sentinel.bus
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as err, client.websocket_connect("/ws" + query):
            pass
        assert err.value.code == 1008
        assert bus.subscriber_count == 0  # never subscribed


def test_ws_accepts_a_valid_token() -> None:
    app = make_app()
    with (
        TestClient(app) as client,
        client.websocket_connect(f"/ws?token={token_for('viewer')}") as ws,
    ):
        assert ws.receive_json()["type"] == "metrics.tick"


def test_ws_is_open_when_auth_is_disabled() -> None:
    settings = replace(auth_settings(), admin_password=None)
    app = make_app(settings)
    with (
        TestClient(app) as client,
        client.websocket_connect("/ws") as ws,
    ):
        assert ws.receive_json()["type"] == "metrics.tick"


def test_auth_config_is_public_and_reports_whether_login_is_needed() -> None:
    # The dashboard probes this before signing in, so the login page logs no 401.
    with TestClient(make_app()) as c:
        resp = c.get("/api/auth/config")
        assert resp.status_code == 200
        assert resp.json() == {"auth_required": True}
    with TestClient(make_app(make_state().settings)) as c:
        assert c.get("/api/auth/config").json() == {"auth_required": False}
