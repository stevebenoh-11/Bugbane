"""ASGI entry point for sentinel-executor (internal network only, never published).

Run with `uvicorn --factory sentinel_executor.main:create_app`: settings are read at startup and
the process refuses to start without a real EXECUTOR_SHARED_SECRET.

Request pipeline (docs/API.md "Executor"): signature (401 bad_signature) -> ticket shape (422) ->
expiry (410 ticket_expired) -> action + params (422 validation_error) -> for /execute: ledger
dedupe (D-007) -> run -> record. Refusals raised before anything changes (403 unmanaged_target,
422 validation_error for state limits) are not recorded; execution failures are (HTTP 200,
`status: "failed"`).
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from sentinel_executor import __version__
from sentinel_executor.actions import CATALOG
from sentinel_executor.actions.base import ActionContext, ActionParams, ActionSpec, Preview
from sentinel_executor.adapters.docker_adapter import DockerAdapter
from sentinel_executor.adapters.redis_client import RedisClient
from sentinel_executor.errors import ActionFailed, Refusal
from sentinel_executor.ledger import Ledger, LedgerRecord
from sentinel_executor.settings import ExecutorSettings
from sentinel_executor.tickets import Ticket, expiry_problem, verify_signature

log = logging.getLogger("sentinel_executor")
LOG_FORMAT: Final = "%(asctime)s %(levelname)s %(name)s %(message)s"
Clock = Callable[[], datetime]


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str


class SignedRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket: dict[str, Any]
    signature: str = Field(max_length=256)


class ApiError(Exception):
    def __init__(
        self, status_code: int, code: str, message: str, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _error_body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details or {}}}


def _field_errors(exc: ValidationError, prefix: tuple[str, ...]) -> list[dict[str, Any]]:
    return [
        {"loc": [*prefix, *(str(p) for p in e["loc"])], "msg": e["msg"], "type": e["type"]}
        for e in exc.errors(include_url=False, include_context=False, include_input=False)
    ]


def _validation_error(message: str, errors: list[dict[str, Any]]) -> ApiError:
    return ApiError(422, "validation_error", message, {"errors": errors})


@dataclass(slots=True)
class Runtime:
    settings: ExecutorSettings
    ledger: Ledger
    ctx: ActionContext
    clock: Clock
    clients: tuple[httpx.AsyncClient, ...]

    async def aclose(self) -> None:
        for client in self.clients:
            await client.aclose()


@dataclass(frozen=True, slots=True)
class Authorized:
    ticket: Ticket
    spec: ActionSpec[Any]
    params: ActionParams


def _log_request(endpoint: str, ticket: dict[str, Any] | Ticket, status: str) -> None:
    """One structured line per request; never the secret or the signature."""
    raw = ticket.model_dump(mode="json") if isinstance(ticket, Ticket) else ticket
    fields = {
        "event": "ticket",
        "endpoint": endpoint,
        "ticket_id": str(raw.get("ticket_id", ""))[:80],
        "action_id": str(raw.get("action_id", ""))[:80],
        "origin": str(raw.get("origin", ""))[:20],
        "idempotency_key": str(raw.get("idempotency_key", ""))[:200],
        "status": status,
    }
    log.info(json.dumps(fields, ensure_ascii=True))


def _authorize(rt: Runtime, req: SignedRequest, endpoint: str) -> Authorized:
    try:
        if not verify_signature(rt.settings.shared_secret, req.ticket, req.signature):
            raise ApiError(401, "bad_signature", "ticket signature is invalid")
        try:
            ticket = Ticket.model_validate(req.ticket)
        except ValidationError as exc:
            raise _validation_error("ticket is malformed", _field_errors(exc, ("ticket",))) from exc
        problem = expiry_problem(ticket, rt.clock())
        if problem is not None:
            raise ApiError(410, "ticket_expired", problem)
        spec = CATALOG.get(ticket.action_id)
        if spec is None:
            raise _validation_error(
                f"unknown action {ticket.action_id!r}",
                [
                    {
                        "loc": ["ticket", "action_id"],
                        "msg": "unknown action",
                        "type": "unknown_action",
                    }
                ],
            )
        try:
            params = spec.params_model.model_validate(ticket.params)
        except ValidationError as exc:
            raise _validation_error(
                f"invalid params for {ticket.action_id}",
                _field_errors(exc, ("ticket", "params")),
            ) from exc
    except ApiError as exc:
        _log_request(endpoint, req.ticket, f"rejected:{exc.code}")
        raise
    return Authorized(ticket, spec, params)


def _duplicate_response(record: LedgerRecord) -> dict[str, Any]:
    body: dict[str, Any] = {
        "ticket_id": record.ticket_id,
        "idempotency_key": record.idempotency_key,
        "result": {},
        "started_at": record.created_at,
        "finished_at": None,
        **record.response,
    }
    body["status"] = "duplicate"
    body["original_status"] = record.status
    return body


async def _execute(rt: Runtime, auth: Authorized) -> dict[str, Any]:
    ticket = auth.ticket
    key = ticket.idempotency_key
    async with rt.ledger.key_lock(key):
        existing = await rt.ledger.get(key)
        if existing is not None:
            _log_request("execute", ticket, f"duplicate:{existing.status}")
            return _duplicate_response(existing)
        started_at = iso(rt.clock())
        await rt.ledger.begin(key, ticket.ticket_id, ticket.action_id, started_at)
        error: str | None = None
        try:
            result = await auth.spec.run(rt.ctx, auth.params)
            status: Literal["succeeded", "failed"] = "succeeded"
        except Refusal as exc:
            await rt.ledger.discard(key)  # refused before anything changed: not processed
            _log_request("execute", ticket, f"rejected:{exc.code}")
            raise ApiError(exc.status_code, exc.code, exc.message, exc.details) from exc
        except ActionFailed as exc:
            status, result, error = "failed", exc.result, exc.message
        except Exception as exc:
            log.exception("action %s crashed", ticket.action_id)
            status, result, error = "failed", {}, f"internal error ({type(exc).__name__})"
        finished_at = iso(rt.clock())
        body: dict[str, Any] = {
            "ticket_id": ticket.ticket_id,
            "idempotency_key": key,
            "status": status,
            "result": result,
            "started_at": started_at,
            "finished_at": finished_at,
        }
        if error is not None:
            body["error"] = error
        await rt.ledger.finish(key, status, body, finished_at)
    _log_request("execute", ticket, status)
    return body


async def _simulate(rt: Runtime, auth: Authorized) -> dict[str, Any]:
    try:
        preview = await auth.spec.simulate(rt.ctx, auth.params)
    except Refusal as exc:
        _log_request("simulate", auth.ticket, f"rejected:{exc.code}")
        raise ApiError(exc.status_code, exc.code, exc.message, exc.details) from exc
    except ActionFailed as exc:
        preview = Preview(warnings=[f"execution would fail: {exc.message}"])
    _log_request("simulate", auth.ticket, "simulated")
    return {
        "action_id": auth.ticket.action_id,
        "changes": [c.as_json() for c in preview.changes],
        "warnings": preview.warnings,
    }


def build_runtime(
    settings: ExecutorSettings,
    *,
    docker_transport: httpx.AsyncBaseTransport | None = None,
    admin_transport: httpx.AsyncBaseTransport | None = None,
    clock: Clock | None = None,
    health_poll_s: float = 1.0,
) -> Runtime:
    now: Clock = clock or (lambda: datetime.now(UTC))
    if docker_transport is None and settings.docker.uds is not None:
        docker_transport = httpx.AsyncHTTPTransport(uds=settings.docker.uds)
    docker_http = httpx.AsyncClient(
        transport=docker_transport, base_url=settings.docker.base_url, trust_env=False
    )
    admin_http = httpx.AsyncClient(transport=admin_transport, trust_env=False)
    ctx = ActionContext(
        docker=DockerAdapter(docker_http),
        admin_http=admin_http,
        redis=RedisClient(settings.redis_url),
        settings=settings,
        now=now,
        health_poll_s=health_poll_s,
    )
    return Runtime(
        settings=settings,
        ledger=Ledger.in_dir(settings.state_dir),
        ctx=ctx,
        clock=now,
        clients=(docker_http, admin_http),
    )


def create_app(
    settings: ExecutorSettings | None = None,
    *,
    docker_transport: httpx.AsyncBaseTransport | None = None,
    admin_transport: httpx.AsyncBaseTransport | None = None,
    clock: Clock | None = None,
    health_poll_s: float = 1.0,
) -> FastAPI:
    """Build the app. Without `settings` they are read from the environment (raises
    `SettingsError` when EXECUTOR_SHARED_SECRET is unset or the placeholder)."""
    settings = settings or ExecutorSettings.from_env()
    logging.basicConfig(level=settings.log_level, format=LOG_FORMAT)
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    rt = build_runtime(
        settings,
        docker_transport=docker_transport,
        admin_transport=admin_transport,
        clock=clock,
        health_poll_s=health_poll_s,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        await rt.aclose()

    app = FastAPI(title="Sentinel Executor", version=__version__, lifespan=lifespan)
    app.state.runtime = rt

    @app.exception_handler(ApiError)
    async def on_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code, content=_error_body(exc.code, exc.message, exc.details)
        )

    @app.exception_handler(RequestValidationError)
    async def on_request_validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"loc": [str(p) for p in e.get("loc", ())], "msg": e.get("msg"), "type": e.get("type")}
            for e in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=_error_body("validation_error", "request body is invalid", {"errors": errors}),
        )

    @app.exception_handler(StarletteHTTPException)
    async def on_http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "bad_request")
        return JSONResponse(status_code=exc.status_code, content=_error_body(code, str(exc.detail)))

    @app.get("/health", response_model=HealthResponse)
    async def get_health() -> HealthResponse:
        return HealthResponse(status="ok", version=__version__)

    @app.post("/execute")
    async def post_execute(req: SignedRequest) -> dict[str, Any]:
        return await _execute(rt, _authorize(rt, req, "execute"))

    @app.post("/simulate")
    async def post_simulate(req: SignedRequest) -> dict[str, Any]:
        return await _simulate(rt, _authorize(rt, req, "simulate"))

    return app
