from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from sentinel_executor.main import Runtime, create_app
from sentinel_executor.settings import ExecutorSettings, parse_docker_host
from sentinel_executor.tests.fakes import FakeDocker, FakeRedis, FakeShopAdmin
from sentinel_executor.tests.helpers import ADMIN_TOKEN, SECRET, Clock, TicketFactory, stack

AppFactory = Callable[..., Awaitable[httpx.AsyncClient]]


@pytest.fixture
def docker() -> FakeDocker:
    return stack()


@pytest.fixture
def admin() -> FakeShopAdmin:
    return FakeShopAdmin(ADMIN_TOKEN)


@pytest.fixture
async def redis() -> AsyncIterator[FakeRedis]:
    server = FakeRedis(keys=7)
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def tickets() -> TicketFactory:
    return TicketFactory()


@pytest.fixture
def settings(tmp_path: Path, redis: FakeRedis) -> ExecutorSettings:
    return ExecutorSettings(
        shared_secret=SECRET,
        docker=parse_docker_host("http://docker"),
        state_dir=tmp_path / "state",
        shop_admin_token=ADMIN_TOKEN,
        redis_url=f"redis://127.0.0.1:{redis.port}/0",
        health_wait_s=0.2,
    )


@pytest.fixture
async def make_client(
    settings: ExecutorSettings, docker: FakeDocker, admin: FakeShopAdmin, clock: Clock
) -> AsyncIterator[AppFactory]:
    """Build an app (optionally with other settings) and an httpx client for it."""
    opened: list[tuple[httpx.AsyncClient, Runtime]] = []

    async def factory(app_settings: ExecutorSettings | None = None) -> httpx.AsyncClient:
        app: FastAPI = create_app(
            app_settings or settings,
            docker_transport=docker.transport,
            admin_transport=admin.transport,
            clock=clock,
            health_poll_s=0.01,
        )
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://exec")
        opened.append((client, app.state.runtime))
        return client

    yield factory
    for client, runtime in opened:
        await client.aclose()
        await runtime.aclose()


@pytest.fixture
async def client(make_client: AppFactory) -> httpx.AsyncClient:
    return await make_client()
