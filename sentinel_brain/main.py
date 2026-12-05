"""ASGI entry point for sentinel-brain."""

from fastapi import FastAPI

from sentinel_brain import __version__
from sentinel_brain.api.health import router as health_router


def create_app() -> FastAPI:
    app = FastAPI(title="Sentinel Brain", version=__version__)
    app.include_router(health_router)
    return app


app = create_app()
