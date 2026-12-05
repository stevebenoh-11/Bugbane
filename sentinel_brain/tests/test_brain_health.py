import httpx
import pytest

from sentinel_brain import __version__
from sentinel_brain.main import create_app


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
