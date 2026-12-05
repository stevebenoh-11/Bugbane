"""ASGI entry point for sentinel-executor (internal network only, never published)."""

from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel

from sentinel_executor import __version__


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str


def create_app() -> FastAPI:
    app = FastAPI(title="Sentinel Executor", version=__version__)

    @app.get("/health", response_model=HealthResponse)
    async def get_health() -> HealthResponse:
        return HealthResponse(status="ok", version=__version__)

    return app


app = create_app()
