"""Minimal Redis client (RESP2 over asyncio streams) for `flush_cache`: no extra dependency."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from typing import Final
from urllib.parse import unquote, urlsplit

from sentinel_executor.errors import ActionFailed

_TIMEOUT_S: Final = 5.0


class RedisError(ActionFailed):
    """Redis is unreachable or answered with an error."""


@dataclass(frozen=True, slots=True)
class RedisTarget:
    host: str
    port: int
    db: int
    password: str | None = field(default=None, repr=False)
    username: str | None = None


def parse_redis_url(url: str) -> RedisTarget:
    parts = urlsplit(url)
    if parts.scheme != "redis" or not parts.hostname:
        raise ValueError("REDIS_URL must look like redis://host:port/db")
    path = parts.path.strip("/")
    try:
        db = int(path) if path else 0
        port = parts.port or 6379
    except ValueError as exc:
        raise ValueError("REDIS_URL has an invalid port or db number") from exc
    return RedisTarget(
        host=parts.hostname,
        port=port,
        db=db,
        password=unquote(parts.password) if parts.password else None,
        username=unquote(parts.username) if parts.username else None,
    )


def encode_command(*args: str) -> bytes:
    out = [f"*{len(args)}\r\n".encode()]
    for arg in args:
        raw = arg.encode("utf-8")
        out.append(b"$%d\r\n%s\r\n" % (len(raw), raw))
    return b"".join(out)


async def _read_reply(reader: asyncio.StreamReader) -> str | int | None:
    line = (await reader.readline()).rstrip(b"\r\n")
    if not line:
        raise RedisError("redis closed the connection")
    kind, rest = line[:1], line[1:].decode("utf-8", errors="replace")
    if kind == b"+":
        return rest
    if kind == b"-":
        raise RedisError(f"redis error: {rest[:200]}")
    if kind == b":":
        return int(rest)
    if kind == b"$":
        size = int(rest)
        if size < 0:
            return None
        data = await reader.readexactly(size + 2)
        return data[:-2].decode("utf-8", errors="replace")
    raise RedisError(f"unexpected redis reply type {kind!r}")


class RedisClient:
    def __init__(self, url: str) -> None:
        self._target = parse_redis_url(url)

    @property
    def target(self) -> RedisTarget:
        return self._target

    async def run(self, *command: str) -> str | int | None:
        """Open a connection, authenticate/select as configured, run one command, close."""
        try:
            return await asyncio.wait_for(self._run(command), timeout=_TIMEOUT_S)
        except (OSError, TimeoutError, asyncio.IncompleteReadError, ValueError) as exc:
            raise RedisError(f"redis {command[0]} failed: {type(exc).__name__}") from exc

    async def _run(self, command: tuple[str, ...]) -> str | int | None:
        t = self._target
        reader, writer = await asyncio.open_connection(t.host, t.port)
        try:
            if t.password is not None:
                auth = (t.username, t.password) if t.username else (t.password,)
                writer.write(encode_command("AUTH", *auth))
                await writer.drain()
                await _read_reply(reader)
            if t.db:
                writer.write(encode_command("SELECT", str(t.db)))
                await writer.drain()
                await _read_reply(reader)
            writer.write(encode_command(*command))
            await writer.drain()
            return await _read_reply(reader)
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
