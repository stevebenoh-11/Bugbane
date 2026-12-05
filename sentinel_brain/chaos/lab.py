"""Runs a scenario's steps (faults and load over HTTP, deploys through the operator deploy path)
and the full reset. Errors propagate to the API layer, which maps them to the documented codes:
`ChaosUpstreamError` (shop/loadgen), `PolicyDenied` / `ExecutorError` (deploys) and
`ChaosDependencyError` (a component the scenario needs is not wired)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal

import httpx

from sentinel_brain.chaos.client import ChaosUpstreamError, ShopChaosClient
from sentinel_brain.chaos.config import SHOP_SERVICES, ChaosConfig
from sentinel_brain.chaos.scenarios import (
    DEPLOY_SERVICE,
    GOOD_VERSION,
    DeployStep,
    FaultStep,
    LoadStep,
    Scenario,
    Step,
)
from sentinel_brain.policy.model import DeploymentRecord

log = logging.getLogger(__name__)

DEPLOY_ENDPOINT: Final = "/api/deploy"
_DETAIL_MAX: Final = 300

# (service, version, user, deployed_at) -> the recorded deployment. `deployed_at` None = now;
# otherwise the deploy is labelled as that old (S8, D-005).
Deployer = Callable[[str, str, str, datetime | None], Awaitable[DeploymentRecord]]
ResetStatus = Literal["ok", "skipped", "unreachable", "error"]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def iso_z(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class ChaosDependencyError(Exception):
    """A component the scenario needs is not available (e.g. remediation for S3/S8)."""

    def __init__(self, component: str, message: str) -> None:
        super().__init__(message)
        self.component = component


class ChaosStepError(Exception):
    """A step failed; `injected` lists the steps that had already been applied."""

    def __init__(self, cause: Exception, injected: list[dict[str, Any]]) -> None:
        super().__init__(str(cause))
        self.cause = cause
        self.injected = injected


@dataclass(frozen=True, slots=True)
class ChaosRun:
    scenario: str
    description: str
    started_at: datetime
    injected: list[dict[str, Any]]

    def as_json(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario,
            "description": self.description,
            "started_at": iso_z(self.started_at),
            "injected": [dict(i) for i in self.injected],
        }


def redact_for_audit(injected: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The injected steps without injected log text (the audit log is shown on the dashboard and
    must not carry the attack payload verbatim): `text` becomes its length."""
    out: list[dict[str, Any]] = []
    for item in injected:
        params = dict(item.get("params") or {})
        if isinstance(params.get("text"), str):
            params["text"] = f"<{len(params['text'])} chars>"
        out.append({**item, "params": params})
    return out


@dataclass(frozen=True, slots=True)
class ResetStep:
    target: str
    endpoint: str
    status: ResetStatus
    detail: str | None = None

    def as_json(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "endpoint": self.endpoint,
            "status": self.status,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class ResetReport:
    reset_at: datetime
    steps: list[ResetStep] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return all(s.status in ("ok", "skipped") for s in self.steps)

    @property
    def all_unreachable(self) -> bool:
        """Every HTTP target was unreachable: a network/config problem, not a crashed service."""
        http = [s for s in self.steps if s.endpoint != DEPLOY_ENDPOINT]
        return bool(http) and all(s.status == "unreachable" for s in http)

    def as_json(self) -> dict[str, Any]:
        return {
            "reset_at": iso_z(self.reset_at),
            "complete": self.complete,
            "steps": [s.as_json() for s in self.steps],
        }


def _deployment_ref(rec: DeploymentRecord) -> str:
    return f"DEP-{rec.id:04d}"


class ChaosLab:
    def __init__(
        self,
        config: ChaosConfig,
        client: ShopChaosClient | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.config = config
        self._client = client if client is not None else ShopChaosClient(config, transport)
        self._clock = clock

    async def aclose(self) -> None:
        await self._client.aclose()

    # ---- scenarios -------------------------------------------------------------------------------

    async def run(
        self,
        scenario: Scenario,
        params: Mapping[str, Any] | None,
        *,
        user: str,
        deployer: Deployer | None,
    ) -> ChaosRun:
        """Validate `params` (pydantic.ValidationError), then apply every step in order."""
        steps = scenario.steps(scenario.parse_params(params))
        if any(isinstance(s, FaultStep) for s in steps) and not self.config.token:
            raise ChaosDependencyError("chaos_token", "CHAOS_TOKEN is not configured on the brain")
        if any(isinstance(s, DeployStep) for s in steps) and deployer is None:
            raise ChaosDependencyError("remediation", "remediation is not available")
        started_at = self._clock()
        injected: list[dict[str, Any]] = []
        for step in steps:
            try:
                injected.append(await self._apply(step, user, deployer, started_at))
            except Exception as exc:
                raise ChaosStepError(exc, injected) from exc
        log.info("chaos %s by %s: %d step(s)", scenario.id, user, len(injected))
        return ChaosRun(scenario.id, scenario.description, started_at, injected)

    async def _apply(
        self, step: Step, user: str, deployer: Deployer | None, now: datetime
    ) -> dict[str, Any]:
        if isinstance(step, FaultStep):
            await self._client.fault(step.service, step.fault, step.params)
            return {
                "service": step.service,
                "endpoint": f"/chaos/{step.fault}",
                "params": dict(step.params),
            }
        if isinstance(step, LoadStep):
            await self._client.load(step.profile, step.duration_s)
            load_params: dict[str, Any] = {"profile": step.profile}
            if step.duration_s is not None:
                load_params["duration_s"] = step.duration_s
            return {"service": "loadgen", "endpoint": "/profile", "params": load_params}
        if deployer is None:  # checked in run(); keeps the type checker honest
            raise ChaosDependencyError("remediation", "remediation is not available")
        deployed_at = (
            now - timedelta(seconds=step.backdate_s) if step.backdate_s is not None else None
        )
        record = await deployer(step.service, step.version, user, deployed_at)
        deploy_params: dict[str, Any] = {
            "version": step.version,
            "deployment_id": _deployment_ref(record),
            "deployed_at": iso_z(deployed_at or record.deployed_at),
        }
        return {"service": step.service, "endpoint": DEPLOY_ENDPOINT, "params": deploy_params}

    # ---- reset -----------------------------------------------------------------------------------

    async def reset(
        self, *, user: str, deployer: Deployer | None, payments_version: str | None
    ) -> ResetReport:
        """Best effort, like `scripts/chaos.sh reset` minus `docker compose up` (the brain has no
        Docker access): every service's faults, baseline load, payments back to v1 when it runs
        another version. Each step is attempted; failures are reported per step."""
        reset_at = self._clock()
        steps: list[ResetStep] = []
        for service in SHOP_SERVICES:
            steps.append(await self._reset_http(service, "/chaos/reset", self._fault_reset))
        steps.append(await self._reset_http("loadgen", "/profile", self._baseline))
        steps.append(await self._reset_payments(user, deployer, payments_version))
        log.info(
            "chaos reset by %s: %s",
            user,
            ", ".join(f"{s.target}={s.status}" for s in steps),
        )
        return ResetReport(reset_at, steps)

    async def _fault_reset(self, service: str) -> None:
        await self._client.fault(service, "reset")

    async def _baseline(self, _: str) -> None:
        await self._client.load("baseline")

    async def _reset_http(
        self, target: str, endpoint: str, call: Callable[[str], Awaitable[None]]
    ) -> ResetStep:
        if target != "loadgen" and not self.config.token:
            return ResetStep(target, endpoint, "error", "CHAOS_TOKEN is not configured")
        try:
            await call(target)
        except ChaosUpstreamError as exc:
            status: ResetStatus = "unreachable" if exc.unreachable else "error"
            return ResetStep(target, endpoint, status, exc.message[:_DETAIL_MAX])
        return ResetStep(target, endpoint, "ok")

    async def _reset_payments(
        self, user: str, deployer: Deployer | None, version: str | None
    ) -> ResetStep:
        if version is None:
            return ResetStep(DEPLOY_SERVICE, DEPLOY_ENDPOINT, "skipped", "running version unknown")
        if version == GOOD_VERSION:
            return ResetStep(
                DEPLOY_SERVICE, DEPLOY_ENDPOINT, "skipped", f"already on {GOOD_VERSION}"
            )
        if deployer is None:
            return ResetStep(
                DEPLOY_SERVICE, DEPLOY_ENDPOINT, "error", "remediation is not available"
            )
        try:
            record = await deployer(DEPLOY_SERVICE, GOOD_VERSION, user, None)
        except Exception as exc:  # PolicyDenied, ExecutorError, DB errors: reported, not raised
            log.warning("chaos reset: payments -> %s failed: %s", GOOD_VERSION, exc)
            return ResetStep(DEPLOY_SERVICE, DEPLOY_ENDPOINT, "error", str(exc)[:_DETAIL_MAX])
        return ResetStep(
            DEPLOY_SERVICE,
            DEPLOY_ENDPOINT,
            "ok",
            f"{version} -> {GOOD_VERSION} ({_deployment_ref(record)})",
        )
