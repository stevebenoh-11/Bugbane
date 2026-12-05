import httpx
import pytest

from sentinel_executor import __version__


@pytest.mark.unit
async def test_health_reports_ok_with_version(client: httpx.AsyncClient) -> None:
    # Act
    response = await client.get("/health")

    # Assert
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


@pytest.mark.unit
async def test_unknown_path_uses_the_error_body_format(client: httpx.AsyncClient) -> None:
    response = await client.get("/nope")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
