"""Minimal read-only Docker Engine API client (through the docker-socket-proxy).

Only GET requests are ever issued: Sentinel's brain observes, the executor acts (BUILD_PLAN).
"""

from __future__ import annotations

import json
import logging
import re
import struct
from collections.abc import AsyncIterator, Callable
from typing import Any, Final

import httpx

from sentinel_brain.collectors.prometheus import CollectorError

log = logging.getLogger(__name__)

SERVICE_LABEL: Final = "sentinel.service"
_ID_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_STREAMS: Final = {0: "stdin", 1: "stdout", 2: "stderr"}
_HEADER: Final = struct.Struct(">BxxxI")


class DockerError(CollectorError):
    """The Docker API (or the socket proxy) failed or returned something unusable."""


class FrameParser:
    """Incremental parser for Docker's multiplexed log stream (non-TTY containers).

    Each frame is an 8-byte header (stream type byte, 3 zero bytes, big-endian uint32 payload
    length) followed by the payload. Frames may be split across chunks and a chunk may hold several
    frames; lines may span frames. Output is complete lines per stream, without the newline.
    A stream that does not start with a valid header (TTY container) is treated as raw stdout.
    """

    def __init__(self, max_line: int = 64 * 1024) -> None:
        self._buf = bytearray()
        self._pending: dict[str, bytearray] = {}
        self._max_line = max_line
        self._raw: bool | None = None

    def feed(self, chunk: bytes) -> list[tuple[str, str]]:
        self._buf.extend(chunk)
        out: list[tuple[str, str]] = []
        if self._raw is None:
            if len(self._buf) < 4:
                return out
            self._raw = not (self._buf[0] in _STREAMS and self._buf[1:4] == b"\x00\x00\x00")
        if self._raw:
            data = bytes(self._buf)
            self._buf.clear()
            self._lines("stdout", data, out)
            return out
        while len(self._buf) >= _HEADER.size:
            kind, length = _HEADER.unpack_from(self._buf)
            end = _HEADER.size + length
            if len(self._buf) < end:
                break
            payload = bytes(self._buf[_HEADER.size : end])
            del self._buf[:end]
            self._lines(_STREAMS.get(kind, "stdout"), payload, out)
        return out

    def flush(self) -> list[tuple[str, str]]:
        """Emit whatever partial lines are left (end of stream)."""
        out = [(stream, _decode(buf)) for stream, buf in self._pending.items() if buf]
        self._pending.clear()
        return out

    def _lines(self, stream: str, data: bytes, out: list[tuple[str, str]]) -> None:
        pending = self._pending.setdefault(stream, bytearray())
        pending.extend(data)
        while True:
            idx = pending.find(b"\n")
            if idx < 0:
                break
            out.append((stream, _decode(pending[:idx])))
            del pending[: idx + 1]
        while len(pending) > self._max_line:  # a runaway line without newline: cut it
            out.append((stream, _decode(pending[: self._max_line])))
            del pending[: self._max_line]


def as_obj(value: object) -> dict[str, Any]:
    """A JSON sub-object, or {} when it is missing or not an object."""
    return value if isinstance(value, dict) else {}


def _decode(raw: bytes | bytearray) -> str:
    return bytes(raw).decode("utf-8", errors="replace").rstrip("\r")


def _check_id(container_id: str) -> str:
    if not _ID_RE.match(container_id):
        raise DockerError(f"invalid container id {container_id!r}")
    return container_id


def _label_filter(**extra: list[str]) -> str:
    return json.dumps({"label": [SERVICE_LABEL], **extra})


class DockerClient:
    """Read-only Docker API calls. `client` must have `base_url` set to the proxy's HTTP URL."""

    def __init__(self, client: httpx.AsyncClient, request_timeout_s: float = 10.0) -> None:
        self._client = client
        self._timeout = httpx.Timeout(request_timeout_s)

    async def _get_json(self, path: str, params: dict[str, str] | None = None) -> Any:
        try:
            resp = await self._client.get(path, params=params, timeout=self._timeout)
        except httpx.HTTPError as exc:
            raise DockerError(f"GET {path} failed: {exc!r}") from exc
        if resp.status_code != 200:
            raise DockerError(f"GET {path} returned HTTP {resp.status_code}")
        try:
            return resp.json()
        except ValueError as exc:
            raise DockerError(f"GET {path} returned invalid JSON") from exc

    async def list_containers(self) -> list[dict[str, Any]]:
        """Every container (running or not) carrying a `sentinel.service` label."""
        body = await self._get_json("/containers/json", {"all": "1", "filters": _label_filter()})
        if not isinstance(body, list):
            raise DockerError("container list is not a JSON array")
        return [c for c in body if isinstance(c, dict)]

    async def inspect(self, container_id: str) -> dict[str, Any]:
        body = await self._get_json(f"/containers/{_check_id(container_id)}/json")
        if not isinstance(body, dict):
            raise DockerError("inspect result is not a JSON object")
        return body

    async def stats(self, container_id: str) -> dict[str, Any]:
        body = await self._get_json(
            f"/containers/{_check_id(container_id)}/stats",
            {"stream": "false", "one-shot": "true"},
        )
        if not isinstance(body, dict):
            raise DockerError("stats result is not a JSON object")
        return body

    async def events(
        self, since: int | None = None, on_connect: Callable[[], None] | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream container events of sentinel-labelled containers, one JSON object per line."""
        params = {"filters": _label_filter(type=["container"])}
        if since is not None:
            params["since"] = str(since)
        try:
            async with self._client.stream("GET", "/events", params=params) as resp:
                if resp.status_code != 200:
                    await resp.aread()
                    raise DockerError(f"GET /events returned HTTP {resp.status_code}")
                if on_connect is not None:
                    on_connect()
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        item = json.loads(line)
                    except ValueError:
                        log.warning("skipping malformed docker event line")
                        continue
                    if isinstance(item, dict):
                        yield item
        except httpx.HTTPError as exc:
            raise DockerError(f"event stream failed: {exc!r}") from exc

    async def logs(
        self, container_id: str, since: int, *, timestamps: bool = False
    ) -> AsyncIterator[tuple[str, str]]:
        """Follow a container's stdout+stderr from `since` (unix seconds); yields (stream, line).

        With `timestamps=True` Docker prefixes every line with an RFC 3339 nano timestamp and a
        space (see `logs.split_docker_timestamp`).
        """
        path = f"/containers/{_check_id(container_id)}/logs"
        params = {
            "follow": "1",
            "stdout": "1",
            "stderr": "1",
            "since": str(since),
            "timestamps": "1" if timestamps else "0",
        }
        parser = FrameParser()
        try:
            async with self._client.stream("GET", path, params=params) as resp:
                if resp.status_code != 200:
                    await resp.aread()
                    raise DockerError(f"GET {path} returned HTTP {resp.status_code}")
                async for chunk in resp.aiter_bytes():
                    for item in parser.feed(chunk):
                        yield item
                for item in parser.flush():
                    yield item
        except httpx.HTTPError as exc:
            raise DockerError(f"log stream failed: {exc!r}") from exc
