"""Runtime LLM toggle (Phase 11, D-075): `LLMClient.use`, GET/PUT /api/settings/llm, and what
GET /api/health shows after a switch."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from sentinel_brain.api.auth import User, issue_token
from sentinel_brain.api.errors import install_error_handlers
from sentinel_brain.api.health import router as health_router
from sentinel_brain.api.settings import router as settings_router
from sentinel_brain.api.state import AppState
from sentinel_brain.llm.broken_provider import BrokenProvider
from sentinel_brain.llm.client import LLMClient
from sentinel_brain.llm.factory import build_gateway
from sentinel_brain.llm.provider import LLMCallError, Message
from sentinel_brain.settings import BrainSettings
from sentinel_brain.tests.brain_api_support import make_state


def _gateway(provider: str = "mock") -> LLMClient:
    return build_gateway(BrainSettings.from_env({"LLM_PROVIDER": provider}))


async def _call(gw: LLMClient) -> Any:
    return await gw.complete_json(
        agent="diagnoser",
        incident_id=1,
        prompt_version="diagnoser@1",
        system="sys",
        messages=[Message(role="user", text="hi")],
        schema={},
    )


# ---- LLMClient.use -------------------------------------------------------------------------------


def _view(gw: LLMClient) -> tuple[str, str, str | None, str | None]:
    """(active, status, degraded_reason, override), read fresh (no mypy narrowing)."""
    return gw.active, gw.status, gw.degraded_reason, gw.override


def test_use_switches_the_provider_and_back() -> None:
    gw = _gateway("mock")
    assert gw.configured == "mock"
    assert _view(gw) == ("mock", "ok", None, None)
    gw.use("broken")
    assert _view(gw) == ("broken", "down", "simulated_outage", "broken")
    gw.use("none")
    assert _view(gw) == ("none", "disabled", "disabled", "none")
    gw.use("default")
    assert _view(gw) == ("mock", "ok", None, None)


def _breaker(gw: LLMClient) -> str:
    return gw.breaker.state


async def test_broken_fails_calls_and_default_closes_the_breaker() -> None:
    gw = _gateway("mock")
    gw.use("broken")
    for _ in range(3):
        with pytest.raises(LLMCallError):
            await _call(gw)
    assert _breaker(gw) == "open"
    gw.use("default")
    assert _breaker(gw) == "closed" and gw.status == "ok"


def test_env_broken_is_a_down_outage_and_none_is_disabled() -> None:
    broken = _gateway("broken")
    assert isinstance(broken.provider, BrokenProvider)
    assert (broken.configured, broken.active, broken.status) == ("broken", "broken", "down")
    none = _gateway("none")
    assert (none.configured, none.active, none.status) == ("none", "none", "disabled")
    none.use("broken")
    none.use("default")
    assert none.status == "disabled"


def test_unknown_choice_is_rejected() -> None:
    gw = _gateway("mock")
    with pytest.raises(ValueError):
        gw.use("openai")  # type: ignore[arg-type]
    assert gw.active == "mock"


async def test_aclose_closes_the_configured_provider_after_a_switch() -> None:
    closed: list[str] = []

    class Closing(BrokenProvider):
        name = "mock"

        async def aclose(self) -> None:
            closed.append("configured")

    gw = _gateway("mock")
    gw.provider = gw._configured_provider = Closing()
    gw.use("broken")
    await gw.aclose()
    assert closed == ["configured"]


# ---- API -----------------------------------------------------------------------------------------


@dataclass
class FakeAudit:
    entries: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    fail: bool = False

    async def append(
        self, actor: str, event: str, payload: Mapping[str, Any], ts: datetime | None = None
    ) -> None:
        if self.fail:
            raise RuntimeError("db down")
        self.entries.append((actor, event, dict(payload)))


@dataclass
class Env:
    client: httpx.AsyncClient
    state: AppState
    gateway: LLMClient
    audit: FakeAudit
    app: FastAPI


@pytest.fixture
async def env() -> AsyncIterator[Env]:
    gateway = _gateway("mock")
    state = make_state()
    state.llm_status = lambda: gateway.status
    state.degraded_mode = lambda: gateway.status != "ok"  # what InvestigationAgent reports
    audit = FakeAudit()
    state.audit = audit  # type: ignore[assignment]
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(health_router)
    app.include_router(settings_router)
    app.state.sentinel = state
    app.state.runtime = SimpleNamespace(gateway=gateway)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield Env(client, state, gateway, audit, app)


async def test_get_llm_reports_the_active_provider(env: Env) -> None:
    r = await env.client.get("/api/settings/llm")
    assert r.status_code == 200
    assert r.json() == {
        "provider": "mock",
        "configured": "mock",
        "status": "ok",
        "degraded_reason": None,
    }


async def test_put_broken_then_default_is_audited_and_shows_in_health(env: Env) -> None:
    r = await env.client.put("/api/settings/llm", json={"provider": "broken"})
    assert r.status_code == 200
    assert r.json() == {
        "provider": "broken",
        "configured": "mock",
        "status": "down",
        "degraded_reason": "simulated_outage",
    }
    health = (await env.client.get("/api/health")).json()
    assert health["components"]["llm"] == "down"
    assert health["degraded_mode"] is True
    assert health["status"] == "degraded"

    r = await env.client.put("/api/settings/llm", json={"provider": "none"})
    assert r.json()["status"] == "disabled"
    assert (await env.client.get("/api/health")).json()["components"]["llm"] == "disabled"

    r = await env.client.put("/api/settings/llm", json={"provider": "default"})
    assert r.json() == {
        "provider": "mock",
        "configured": "mock",
        "status": "ok",
        "degraded_reason": None,
    }
    health = (await env.client.get("/api/health")).json()
    assert health["components"]["llm"] == "ok" and health["degraded_mode"] is False
    assert env.audit.entries == [
        (
            "user:admin",
            "settings.llm",
            {"from": "mock", "to": "broken", "choice": "broken", "configured": "mock"},
        ),
        (
            "user:admin",
            "settings.llm",
            {"from": "broken", "to": "none", "choice": "none", "configured": "mock"},
        ),
        (
            "user:admin",
            "settings.llm",
            {"from": "none", "to": "mock", "choice": "default", "configured": "mock"},
        ),
    ]


async def test_put_llm_validates_the_choice(env: Env) -> None:
    for body in ({"provider": "anthropic"}, {"provider": ""}, {}):
        r = await env.client.put("/api/settings/llm", json=body)
        assert r.status_code == 422, body
        assert r.json()["error"]["code"] == "validation_error"
    assert env.gateway.active == "mock" and env.audit.entries == []


async def test_put_llm_changes_nothing_when_the_audit_fails(env: Env) -> None:
    env.audit.fail = True
    r = await env.client.put("/api/settings/llm", json={"provider": "broken"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_unavailable"
    assert env.gateway.active == "mock"


async def test_llm_settings_without_a_gateway_answer_503(env: Env) -> None:
    env.app.state.runtime = SimpleNamespace(gateway=None)
    for method, body in (("GET", None), ("PUT", {"provider": "none"})):
        r = await env.client.request(method, "/api/settings/llm", json=body)
        assert r.status_code == 503, method
        assert r.json()["error"]["details"] == {"component": "llm"}


async def test_put_llm_needs_admin_when_auth_is_on(env: Env) -> None:
    password = "pw-for-tests"  # noqa: S105 - test fixture
    env.state.settings = replace(env.state.settings, jwt_secret="s" * 40, admin_password=password)

    def headers(role: str) -> dict[str, str]:
        token = issue_token(env.state.settings, User("ops", role))  # type: ignore[arg-type]
        return {"Authorization": f"Bearer {token}"}

    assert (await env.client.get("/api/settings/llm")).status_code == 401
    assert (await env.client.get("/api/settings/llm", headers=headers("viewer"))).status_code == 200
    body = {"provider": "broken"}
    r = await env.client.put("/api/settings/llm", json=body, headers=headers("operator"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert env.gateway.active == "mock"
    r = await env.client.put("/api/settings/llm", json=body, headers=headers("admin"))
    assert r.status_code == 200 and r.json()["provider"] == "broken"
    assert env.audit.entries[-1][0] == "user:ops"
