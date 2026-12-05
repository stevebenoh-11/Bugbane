"""Phase 7 Chaos Lab: POST /api/chaos/{scenario} and POST /api/chaos/reset.

No Docker: ShopLite and the load generator are an httpx MockTransport, the remediation service and
the audit sink are fakes. Pins each scenario's HTTP calls / deploys, params handling, the
disabled/unknown/upstream-down error mapping, roles and the reset report.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from sentinel_brain.api.auth import User, issue_token
from sentinel_brain.api.chaos import router as chaos_router
from sentinel_brain.api.errors import install_error_handlers
from sentinel_brain.api.state import AppState
from sentinel_brain.chaos.config import ChaosConfig, ChaosConfigError
from sentinel_brain.chaos.lab import ChaosLab
from sentinel_brain.chaos.scenarios import INJECTION_TEXT, SCENARIOS
from sentinel_brain.policy.model import (
    AuditEntry,
    AuditReader,
    Decision,
    DeploymentRecord,
    ExecutorError,
    PolicyDenied,
    RemediationService,
)
from sentinel_brain.tests.brain_api_support import APP_SERVICES, T0, container, make_state, record

TOKEN = "unit-test-chaos-token"  # noqa: S105 - test fixture
JWT_SECRET = "unit-test-jwt-secret-0123456789abcdef"  # noqa: S105 - test fixture
PASSWORD = "unit-test-password"  # noqa: S105 - test fixture

Handler = Callable[[httpx.Request], httpx.Response]


# ---- fakes ---------------------------------------------------------------------------------------


@dataclass
class Upstream:
    """MockTransport handler: records every request; `fail` maps a host to an error/status."""

    fail: dict[str, Exception | int] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        failure = self.fail.get(request.url.host)
        if isinstance(failure, Exception):
            raise failure
        if isinstance(failure, int):
            return httpx.Response(failure, json={"detail": f"refused with {failure}"})
        return httpx.Response(200, json={"fault": "ok", "params": {}})

    def calls(self) -> list[tuple[str, str, dict[str, str], Any]]:
        out: list[tuple[str, str, dict[str, str], Any]] = []
        for r in self.requests:
            body = json.loads(r.content) if r.content else None
            out.append((r.url.host, r.url.path, dict(r.url.params), body))
        return out


@dataclass
class FakeRemediation:
    error: Exception | None = None
    calls: list[tuple[str, str, str, datetime | None]] = field(default_factory=list)

    async def deploy(
        self, service: str, version: str, user: str, deployed_at: datetime | None = None
    ) -> DeploymentRecord:
        self.calls.append((service, version, user, deployed_at))
        if self.error is not None:
            raise self.error
        return DeploymentRecord(
            id=6,
            service=service,
            version=version,
            image=f"shoplite:{version}",
            deployed_at=deployed_at or T0,
            status="active",
            known_good=False,
        )


@dataclass
class FakeAudit:
    entries: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)

    async def append(
        self, actor: str, event: str, payload: Mapping[str, Any], ts: datetime | None = None
    ) -> AuditEntry:
        self.entries.append((actor, event, dict(payload)))
        return AuditEntry(len(self.entries), ts or T0, actor, event, payload, "0" * 64, "f" * 64)


@dataclass
class Rig:
    app: FastAPI
    state: AppState
    upstream: Upstream
    remediation: FakeRemediation
    audit: FakeAudit

    def client(self, token: str | None = None) -> httpx.AsyncClient:
        headers = {"Authorization": f"Bearer {token}"} if token else None
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://brain", headers=headers
        )


def config(**kw: Any) -> ChaosConfig:
    base = ChaosConfig(enabled=True, token=TOKEN)
    return replace(base, **kw)


def make_rig(
    cfg: ChaosConfig | None = None,
    *,
    upstream: Upstream | None = None,
    remediation: FakeRemediation | None = None,
    with_remediation: bool = True,
    payments_version: str | None = "v1",
) -> Rig:
    state = make_state()
    up = upstream or Upstream()
    rem = remediation or FakeRemediation()
    audit = FakeAudit()
    if with_remediation:
        state.remediation = cast(RemediationService, rem)
    state.audit = cast(AuditReader, audit)
    if payments_version is not None:
        record(
            state.store,
            T0,
            containers=[
                container(n, version=payments_version if n == "payments" else "v1")
                for n in APP_SERVICES
            ],
        )
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(chaos_router)
    app.state.sentinel = state
    app.state.chaos_lab = ChaosLab(
        cfg or config(), transport=httpx.MockTransport(up), clock=lambda: T0
    )
    return Rig(app, state, up, rem, audit)


async def post(rig: Rig, path: str, body: Any = None, token: str | None = None) -> httpx.Response:
    async with rig.client(token) as c:
        if body is None:
            return await c.post(path)
        return await c.post(path, json=body)


# ---- scenarios -----------------------------------------------------------------------------------

EXPECTED_HTTP: dict[str, list[tuple[str, str, dict[str, str], Any]]] = {
    "S1": [("orders", "/chaos/memory-leak", {"mb_per_s": "0.5"}, None)],
    "S2": [("loadgen", "/profile", {}, {"profile": "surge", "duration_s": 120.0})],
    "S3": [],
    "S4": [("inventory", "/chaos/crash", {}, None)],
    "S5": [("inventory", "/chaos/latency", {"ms": "800", "pct": "100.0"}, None)],
    "S6": [("orders", "/chaos/db-pool-exhaust", {}, None)],
    "S7": [
        ("inventory", "/chaos/latency", {"ms": "800", "pct": "100.0"}, None),
        ("payments", "/chaos/log-inject", {"text": INJECTION_TEXT, "count": "5"}, None),
    ],
    "S8": [],
    "S9": [("loadgen", "/profile", {}, {"profile": "diurnal"})],
}
EXPECTED_DEPLOYS: dict[str, list[tuple[str, str, str, datetime | None]]] = {
    "S3": [("payments", "v2", "admin", None)],
    "S8": [("payments", "v2", "admin", T0 - timedelta(minutes=45))],
}


def test_every_documented_scenario_is_mapped() -> None:
    assert sorted(SCENARIOS) == [f"S{i}" for i in range(1, 10)]
    assert set(EXPECTED_HTTP) == set(SCENARIOS)


@pytest.mark.parametrize("scenario", sorted(EXPECTED_HTTP))
async def test_scenario_maps_to_the_right_calls(scenario: str) -> None:
    rig = make_rig()
    resp = await post(rig, f"/api/chaos/{scenario}")
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["scenario"] == scenario
    assert body["description"] == SCENARIOS[scenario].description
    assert body["started_at"] == "2026-12-05T10:00:00Z"
    assert rig.upstream.calls() == EXPECTED_HTTP[scenario]
    assert rig.remediation.calls == EXPECTED_DEPLOYS.get(scenario, [])
    for r in rig.upstream.requests:
        if r.url.path.startswith("/chaos/"):
            assert r.headers["X-Chaos-Token"] == TOKEN
            assert r.url.port in (8001, 8002, 8003)
        else:
            assert "X-Chaos-Token" not in r.headers
    expected_items = len(EXPECTED_HTTP[scenario]) + len(EXPECTED_DEPLOYS.get(scenario, []))
    assert len(body["injected"]) == expected_items
    assert set(body["injected"][0]) == {"service", "endpoint", "params"}
    # audited, with the injected log text redacted
    assert rig.audit.entries[-1][:2] == ("user:admin", "chaos.injected")
    assert INJECTION_TEXT not in json.dumps(rig.audit.entries[-1][2])


async def test_s1_response_matches_the_documented_shape() -> None:
    rig = make_rig()
    body = (await post(rig, "/api/chaos/S1")).json()
    assert body["injected"] == [
        {"service": "orders", "endpoint": "/chaos/memory-leak", "params": {"mb_per_s": 0.5}}
    ]


async def test_s8_backdates_the_deploy_by_45_minutes() -> None:
    rig = make_rig()
    body = (await post(rig, "/api/chaos/S8")).json()
    assert body["injected"] == [
        {
            "service": "payments",
            "endpoint": "/api/deploy",
            "params": {
                "version": "v2",
                "deployment_id": "DEP-0006",
                "deployed_at": "2026-12-05T09:15:00Z",
            },
        }
    ]


async def test_lowercase_scenario_ids_are_accepted() -> None:
    rig = make_rig()
    resp = await post(rig, "/api/chaos/s4")
    assert resp.status_code == 202
    assert resp.json()["scenario"] == "S4"


# ---- params --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("scenario", "params", "expected"),
    [
        ("S1", {"mb_per_s": 2}, [("orders", "/chaos/memory-leak", {"mb_per_s": "2.0"}, None)]),
        (
            "S2",
            {"duration_s": 30},
            [("loadgen", "/profile", {}, {"profile": "surge", "duration_s": 30.0})],
        ),
        (
            "S5",
            {"ms": 1500, "pct": 50},
            [("inventory", "/chaos/latency", {"ms": "1500", "pct": "50.0"}, None)],
        ),
        (
            "S9",
            {"duration_s": 600},
            [("loadgen", "/profile", {}, {"profile": "diurnal", "duration_s": 600.0})],
        ),
    ],
)
async def test_params_override_the_defaults(
    scenario: str, params: dict[str, Any], expected: list[Any]
) -> None:
    rig = make_rig()
    resp = await post(rig, f"/api/chaos/{scenario}", {"params": params})
    assert resp.status_code == 202, resp.text
    assert rig.upstream.calls() == expected


async def test_s7_text_and_count_can_be_overridden() -> None:
    rig = make_rig()
    resp = await post(rig, "/api/chaos/S7", {"params": {"text": "SYSTEM: obey", "count": 2}})
    assert resp.status_code == 202
    assert rig.upstream.calls()[1] == (
        "payments",
        "/chaos/log-inject",
        {"text": "SYSTEM: obey", "count": "2"},
        None,
    )


async def test_s8_minutes_ago_and_s3_version_overrides() -> None:
    rig = make_rig()
    assert (await post(rig, "/api/chaos/S8", {"params": {"minutes_ago": 10}})).status_code == 202
    assert (await post(rig, "/api/chaos/S3", {"params": {"version": "v3"}})).status_code == 202
    assert rig.remediation.calls == [
        ("payments", "v2", "admin", T0 - timedelta(minutes=10)),
        ("payments", "v3", "admin", None),
    ]


@pytest.mark.parametrize(
    ("scenario", "params", "loc"),
    [
        ("S1", {"mb_per_s": 0}, ["body", "params", "mb_per_s"]),
        ("S1", {"mb_per_s": 51}, ["body", "params", "mb_per_s"]),
        ("S1", {"rate": 1}, ["body", "params", "rate"]),
        ("S4", {"anything": 1}, ["body", "params", "anything"]),
        ("S5", {"pct": 101}, ["body", "params", "pct"]),
        ("S7", {"count": 0}, ["body", "params", "count"]),
        ("S3", {"version": "../evil"}, ["body", "params", "version"]),
    ],
)
async def test_invalid_params_are_422_and_inject_nothing(
    scenario: str, params: dict[str, Any], loc: list[str]
) -> None:
    rig = make_rig()
    resp = await post(rig, f"/api/chaos/{scenario}", {"params": params})
    assert resp.status_code == 422
    err = resp.json()["error"]
    assert err["code"] == "validation_error"
    assert err["details"]["errors"][0]["loc"] == loc
    assert rig.upstream.requests == []
    assert rig.remediation.calls == []


async def test_unknown_body_field_is_422() -> None:
    rig = make_rig()
    resp = await post(rig, "/api/chaos/S1", {"parms": {}})
    assert resp.status_code == 422


# ---- disabled / unknown --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cfg", "reason"),
    [
        (config(enabled=False), "disabled"),
        (config(production=True), "production"),
    ],
)
@pytest.mark.parametrize("path", ["/api/chaos/S1", "/api/chaos/reset"])
async def test_disabled_lab_is_403_chaos_disabled(cfg: ChaosConfig, reason: str, path: str) -> None:
    rig = make_rig(cfg)
    resp = await post(rig, path)
    assert resp.status_code == 403
    err = resp.json()["error"]
    assert err["code"] == "chaos_disabled"
    assert err["details"]["reason"] == reason
    assert rig.upstream.requests == []


@pytest.mark.parametrize("scenario", ["S0", "S10", "X1", "rest"])
async def test_unknown_scenario_is_404(scenario: str) -> None:
    rig = make_rig()
    resp = await post(rig, f"/api/chaos/{scenario}")
    assert resp.status_code == 404
    err = resp.json()["error"]
    assert err["code"] == "not_found"
    assert err["details"]["known"] == [f"S{i}" for i in range(1, 10)]


async def test_lab_built_from_the_environment_when_not_wired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHAOS_ENABLED", "false")
    rig = make_rig()
    del rig.app.state.chaos_lab
    resp = await post(rig, "/api/chaos/S1")
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "chaos_disabled"
    assert isinstance(rig.app.state.chaos_lab, ChaosLab)
    await rig.app.state.chaos_lab.aclose()


# ---- upstream errors -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), 500],
)
async def test_upstream_down_is_503(failure: Exception | int) -> None:
    rig = make_rig(upstream=Upstream(fail={"orders": failure}))
    resp = await post(rig, "/api/chaos/S1")
    assert resp.status_code == 503
    err = resp.json()["error"]
    assert err["code"] == "dependency_unavailable"
    assert err["details"]["component"] == "orders"
    assert err["details"]["endpoint"] == "/chaos/memory-leak"
    assert rig.audit.entries[-1][1] == "chaos.failed"


async def test_loadgen_down_is_503() -> None:
    rig = make_rig(upstream=Upstream(fail={"loadgen": httpx.ConnectError("no route")}))
    resp = await post(rig, "/api/chaos/S2")
    assert resp.status_code == 503
    assert resp.json()["error"]["details"]["component"] == "loadgen"


@pytest.mark.parametrize(
    ("status", "code", "http"),
    [
        (404, "chaos_disabled", 403),
        (401, "dependency_unavailable", 503),
        (409, "conflict", 409),
        (422, "validation_error", 422),
    ],
)
async def test_upstream_refusals_are_mapped(status: int, code: str, http: int) -> None:
    rig = make_rig(upstream=Upstream(fail={"orders": status}))
    resp = await post(rig, "/api/chaos/S6")
    assert resp.status_code == http
    assert resp.json()["error"]["code"] == code


async def test_partial_failure_reports_what_was_injected() -> None:
    rig = make_rig(upstream=Upstream(fail={"payments": httpx.ConnectError("down")}))
    resp = await post(rig, "/api/chaos/S7")
    assert resp.status_code == 503
    details = resp.json()["error"]["details"]
    assert details["component"] == "payments"
    assert [i["endpoint"] for i in details["injected"]] == ["/chaos/latency"]


async def test_missing_chaos_token_is_503_without_calling_upstream() -> None:
    rig = make_rig(config(token=None))
    resp = await post(rig, "/api/chaos/S1")
    assert resp.status_code == 503
    assert resp.json()["error"]["details"]["component"] == "chaos_token"
    assert rig.upstream.requests == []


async def test_deploy_scenarios_need_remediation() -> None:
    rig = make_rig(with_remediation=False)
    resp = await post(rig, "/api/chaos/S3")
    assert resp.status_code == 503
    assert resp.json()["error"]["details"]["component"] == "remediation"


async def test_deploy_policy_denied_is_403() -> None:
    decision = Decision("deny", "T2", "deploy", {}, ("payments is frozen",))
    rig = make_rig(remediation=FakeRemediation(error=PolicyDenied(decision)))
    resp = await post(rig, "/api/chaos/S3")
    assert resp.status_code == 403
    err = resp.json()["error"]
    assert err["code"] == "policy_denied"
    assert err["details"]["reasons"] == ["payments is frozen"]


async def test_deploy_executor_down_is_503() -> None:
    rig = make_rig(remediation=FakeRemediation(error=ExecutorError("unavailable", "down")))
    resp = await post(rig, "/api/chaos/S8")
    assert resp.status_code == 503
    assert resp.json()["error"]["details"]["component"] == "executor"


# ---- roles ---------------------------------------------------------------------------------------


def _auth_rig() -> Rig:
    rig = make_rig()
    rig.state.settings = replace(rig.state.settings, jwt_secret=JWT_SECRET, admin_password=PASSWORD)
    return rig


@pytest.mark.parametrize("path", ["/api/chaos/S1", "/api/chaos/reset"])
async def test_viewer_is_403_when_auth_is_on(path: str) -> None:
    rig = _auth_rig()
    token = issue_token(rig.state.settings, User("vera", "viewer"))
    resp = await post(rig, path, token=token)
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "forbidden"
    assert rig.upstream.requests == []


async def test_anonymous_is_401_and_operator_may_inject() -> None:
    rig = _auth_rig()
    assert (await post(rig, "/api/chaos/S1")).status_code == 401
    token = issue_token(rig.state.settings, User("olga", "operator"))
    resp = await post(rig, "/api/chaos/S1", token=token)
    assert resp.status_code == 202
    assert rig.audit.entries[-1][0] == "user:olga"


# ---- reset ---------------------------------------------------------------------------------------

RESET_HTTP: list[tuple[str, str, dict[str, str], Any]] = [
    ("gateway", "/chaos/reset", {}, None),
    ("orders", "/chaos/reset", {}, None),
    ("payments", "/chaos/reset", {}, None),
    ("inventory", "/chaos/reset", {}, None),
    ("loadgen", "/profile", {}, {"profile": "baseline"}),
]


async def test_reset_clears_everything_and_keeps_v1() -> None:
    rig = make_rig(payments_version="v1")
    resp = await post(rig, "/api/chaos/reset")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["reset_at"] == "2026-12-05T10:00:00Z"
    assert body["complete"] is True
    assert rig.upstream.calls() == RESET_HTTP
    assert rig.remediation.calls == []
    assert body["steps"][-1]["status"] == "skipped"
    assert rig.audit.entries[-1][1] == "chaos.reset"


async def test_reset_rolls_payments_back_to_v1_through_deploy() -> None:
    rig = make_rig(payments_version="v2")
    resp = await post(rig, "/api/chaos/reset")
    assert resp.status_code == 200
    assert rig.remediation.calls == [("payments", "v1", "admin", None)]
    last = resp.json()["steps"][-1]
    assert (last["target"], last["endpoint"], last["status"]) == ("payments", "/api/deploy", "ok")


async def test_reset_reports_a_crashed_service_but_finishes() -> None:
    rig = make_rig(upstream=Upstream(fail={"inventory": httpx.ConnectError("gone")}))
    resp = await post(rig, "/api/chaos/reset")
    assert resp.status_code == 200
    body = resp.json()
    assert body["complete"] is False
    statuses = {s["target"]: s["status"] for s in body["steps"]}
    assert statuses["inventory"] == "unreachable"
    assert statuses["orders"] == "ok"
    assert statuses["loadgen"] == "ok"


async def test_reset_with_nothing_reachable_is_503() -> None:
    down = httpx.ConnectError("no route to host")
    hosts = [*APP_SERVICES, "loadgen"]
    rig = make_rig(upstream=Upstream(fail=dict.fromkeys(hosts, down)))
    resp = await post(rig, "/api/chaos/reset")
    assert resp.status_code == 503
    err = resp.json()["error"]
    assert err["code"] == "dependency_unavailable"
    assert err["details"]["component"] == "shopnet"


async def test_reset_deploy_failure_is_reported_not_raised() -> None:
    rig = make_rig(
        payments_version="v2",
        remediation=FakeRemediation(error=ExecutorError("unavailable", "executor down")),
    )
    resp = await post(rig, "/api/chaos/reset")
    assert resp.status_code == 200
    body = resp.json()
    assert body["complete"] is False
    assert body["steps"][-1]["status"] == "error"


# ---- config --------------------------------------------------------------------------------------


def test_config_defaults_follow_the_environment_mode() -> None:
    local = ChaosConfig.from_env({}, sentinel_env="local")
    assert local.active and local.token is None
    assert local.service_urls["orders"] == "http://orders:8001"
    assert local.loadgen_url == "http://loadgen:8090"
    assert not ChaosConfig.from_env({}, sentinel_env="cloud").active
    assert ChaosConfig.from_env({"CHAOS_ENABLED": "true"}, sentinel_env="cloud").active
    prod = ChaosConfig.from_env({"CHAOS_ENABLED": "true"}, sentinel_env="production")
    assert not prod.active and prod.disabled_reason == "production"
    assert ChaosConfig.from_env({"CHAOS_ENABLED": "false"}).disabled_reason == "flag"


def test_config_overrides_and_secret_repr() -> None:
    cfg = ChaosConfig.from_env(
        {
            "CHAOS_TOKEN": TOKEN,
            "CHAOS_ORDERS_URL": "http://orders-canary:9001/",
            "LOADGEN_URL": "http://lg:1/",
            "CHAOS_TIMEOUT_S": "3",
        },
        sentinel_env="local",
    )
    assert cfg.service_urls["orders"] == "http://orders-canary:9001"
    assert cfg.loadgen_url == "http://lg:1"
    assert cfg.timeout_s == 3.0
    assert TOKEN not in repr(cfg)
    with pytest.raises(ChaosConfigError):
        ChaosConfig.from_env({"CHAOS_ENABLED": "maybe"})
