import httpx
import pytest

from sentinel_executor import __version__
from sentinel_executor.main import create_app


@pytest.mark.unit
async def test_health_reports_ok_with_version() -> None:
    # Arrange
    transport = httpx.ASGITransport(app=create_app())

    # Act
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")

    # Assert
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}
