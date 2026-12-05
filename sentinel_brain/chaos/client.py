"""HTTP client for ShopLite's `/chaos/*` endpoints (header `X-Chaos-Token`) and the load
generator's `POST /profile`. Every failure becomes a `ChaosUpstreamError`; the token is never
logged or put in an error message."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Final

import httpx

from sentinel_brain.chaos.config import ChaosConfig

log = logging.getLogger(__name__)

LOADGEN: Final = "loadgen"
CHAOS_TOKEN_HEADER: Final = "X-Chaos-Token"  # noqa: S105 - header name, not a secret
_MAX_ERROR_CHARS: Final = 300

ParamValue = float | int | str


class ChaosUpstreamError(Exception):
    """A ShopLite service or the load generator refused or could not be reached.

    `status_code` is None when the target was unreachable (connection error or timeout)."""

    def __init__(
        self, target: str, endpoint: str, message: str, status_code: int | None = None
    ) -> None:
        super().__init__(message)
        self.target = target
        self.endpoint = endpoint
        self.message = message
        self.status_code = status_code

    @property
    def unreachable(self) -> bool:
        return self.status_code is None


def _detail(response: httpx.Response) -> str:
    """The upstream's error message (FastAPI `detail`), size-capped."""
    try:
        body: Any = response.json()
    except ValueError:
        return response.text[:_MAX_ERROR_CHARS]
    detail = body.get("detail") if isinstance(body, dict) else body
    return str(detail)[:_MAX_ERROR_CHARS]


class ShopChaosClient:
    def __init__(
        self, config: ChaosConfig, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._config = config
        self._http = httpx.AsyncClient(timeout=config.timeout_s, transport=transport)

    def url_of(self, service: str) -> str:
        url = self._config.service_urls.get(service)
        if url is None:
            raise ValueError(f"unknown ShopLite service {service!r}")
        return url

    async def fault(
        self, service: str, fault: str, params: Mapping[str, ParamValue] | None = None
    ) -> dict[str, Any]:
        """POST {service}/chaos/{fault}?params (query parameters, as ShopLite expects)."""
        endpoint = f"/chaos/{fault}"
        headers = {CHAOS_TOKEN_HEADER: self._config.token or ""}
        return await self._post(
            service,
            endpoint,
            self.url_of(service) + endpoint,
            params=dict(params or {}),
            headers=headers,
        )

    async def load(self, profile: str, duration_s: float | None = None) -> dict[str, Any]:
        """POST loadgen /profile {"profile", "duration_s"} (duration None = until changed)."""
        body: dict[str, Any] = {"profile": profile}
        if duration_s is not None:
            body["duration_s"] = duration_s
        return await self._post(
            LOADGEN, "/profile", self._config.loadgen_url + "/profile", json=body
        )

    async def _post(
        self,
        target: str,
        endpoint: str,
        url: str,
        *,
        params: Mapping[str, ParamValue] | None = None,
        json: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        try:
            response = await self._http.post(
                url,
                params=dict(params) if params else None,
                json=dict(json) if json is not None else None,
                headers=dict(headers) if headers else None,
            )
        except httpx.TimeoutException as exc:
            log.warning("chaos: %s %s timed out", target, endpoint)
            raise ChaosUpstreamError(target, endpoint, f"{target} timed out") from exc
        except httpx.HTTPError as exc:
            log.warning("chaos: %s %s unreachable: %s", target, endpoint, type(exc).__name__)
            raise ChaosUpstreamError(
                target, endpoint, f"{target} is unreachable ({type(exc).__name__})"
            ) from exc
        if response.status_code >= 400:
            raise ChaosUpstreamError(
                target,
                endpoint,
                f"{target} answered {response.status_code}: {_detail(response)}",
                response.status_code,
            )
        try:
            body: Any = response.json()
        except ValueError:
            body = {}
        return body if isinstance(body, dict) else {}

    async def aclose(self) -> None:
        await self._http.aclose()
