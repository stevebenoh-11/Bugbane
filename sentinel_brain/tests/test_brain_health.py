from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine as create_sync_engine
from sqlalchemy import text

from sentinel_brain import __version__
from sentinel_brain.api.state import AppState
from sentinel_brain.main import create_app
from sentinel_brain.settings import BrainSettings


def _settings(**kw: object) -> BrainSettings:
    base = BrainSettings.from_env({"COLLECTORS_ENABLED": "false"})
    return replace(base, **kw)  # type: ignore[arg-type]


@pytest.mark.unit
async def test_health_reports_ok_with_version_and_brain_component() -> None:
    # Arrange
    transport = httpx.ASGITransport(app=create_app())

    # Act
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/health")

    # Assert
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["version"] == __version__
    assert body["components"]["brain"] == "ok"
    assert body["baseline"] == {"state": "learning", "progress": 0.0}


@pytest.mark.unit
async def test_health_degraded_when_a_collector_is_down() -> None:
    app = create_app(_settings(collectors_enabled=True))
    state: AppState = app.state.sentinel
    state.collector_status = lambda: {
        "prometheus": "down",
        "docker": "ok",
        "events": "ok",
        "logs": "degraded",
    }
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        body = (await client.get("/api/health")).json()
    assert body["status"] == "degraded"
    assert body["components"]["prometheus"] == "down"
    assert body["components"]["collectors"] == "degraded"
    assert body["components"]["db"] == "disabled"


@pytest.mark.unit
async def test_health_reports_llm_and_degraded_mode() -> None:
    app = create_app(_settings())
    state: AppState = app.state.sentinel
    state.llm_status = lambda: "disabled"
    state.degraded_mode = lambda: True
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        body = (await client.get("/api/health")).json()
    assert body["components"]["llm"] == "disabled"
    assert body["degraded_mode"] is True
    assert body["status"] == "ok"  # a disabled LLM does not degrade the control plane


@pytest.mark.unit
async def test_health_collectors_disabled() -> None:
    transport = httpx.ASGITransport(app=create_app(_settings()))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        body = (await client.get("/api/health")).json()
    assert body["components"]["collectors"] == "disabled"
    assert body["components"]["prometheus"] == "disabled"
    assert body["status"] == "ok"


def test_lifespan_migrates_db_and_syncs_catalog(tmp_path: Path) -> None:
    db = tmp_path / "brain.db"
    app = create_app(_settings(db_url=f"sqlite+aiosqlite:///{db}"))
    with TestClient(app) as client:
        body = client.get("/api/health").json()
        assert body["components"]["db"] == "ok"
        assert client.get("/api/graph").status_code == 200
        assert client.get("/api/services").json()["total"] == 4
    engine = create_sync_engine(f"sqlite:///{db}")
    with engine.connect() as conn:
        assert conn.execute(text("select count(*) from services")).scalar_one() == 6
    engine.dispose()


def test_lifespan_survives_unreachable_db(tmp_path: Path) -> None:
    app = create_app(_settings(db_url=f"sqlite+aiosqlite:///{tmp_path}/missing/dir/x.db"))
    with TestClient(app) as client:
        body = client.get("/api/health").json()
    assert body["components"]["db"] == "down"
    assert body["status"] == "degraded"
