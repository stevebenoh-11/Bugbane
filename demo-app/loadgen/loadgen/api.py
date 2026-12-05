"""Control API: GET /status, POST /profile {"profile": "surge", "duration_s": 120}."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from pydantic import BaseModel, Field

from loadgen.profiles import ProfileName
from loadgen.runner import LoadRunner

MAX_PROFILE_DURATION_S = 3600


class ProfileChange(BaseModel):
    profile: ProfileName
    duration_s: float | None = Field(default=None, gt=0, le=MAX_PROFILE_DURATION_S)


class LoadStatus(BaseModel):
    profile: ProfileName
    duration_s: float | None
    current_rps: float
    stats: dict[str, int]


def create_app(runner: LoadRunner, client: httpx.AsyncClient | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
        task = asyncio.create_task(runner.run())
        try:
            yield
        finally:
            task.cancel()
            await runner.drain()
            if client is not None:
                await client.aclose()

    app = FastAPI(title="ShopLite loadgen", lifespan=lifespan)

    def status() -> LoadStatus:
        return LoadStatus(
            profile=runner.profile.name,
            duration_s=runner.profile.duration_s,
            current_rps=round(runner.current_rps, 1),
            stats=runner.stats.as_dict(),
        )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/status")
    async def get_status() -> LoadStatus:
        return status()

    @app.post("/profile")
    async def set_profile(change: ProfileChange) -> LoadStatus:
        runner.set_profile(change.profile, change.duration_s)
        return status()

    return app
