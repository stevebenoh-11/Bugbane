"""Stateful fakes for executor tests: Docker Engine API, ShopLite admin API, Redis (RESP)."""

from __future__ import annotations

import asyncio
import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any, ClassVar

import httpx

MIB = 1024 * 1024
SHOPLITE_HEALTHCHECK = {
    "Test": ["CMD", "python", "-m", "shoplite.healthcheck"],
    "Interval": 10_000_000_000,
    "Timeout": 5_000_000_000,
    "Retries": 5,
    "StartPeriod": 10_000_000_000,
}


@dataclass
class FakeContainer:
    id: str
    name: str
    image: str
    labels: dict[str, str]
    env: list[str]
    cmd: list[str] | None
    healthcheck: dict[str, Any] | None
    host_config: dict[str, Any]
    networks: dict[str, list[str]]
    created: int
    state: str = "running"
    health: str | None = "healthy"
    exposed_ports: dict[str, Any] = field(default_factory=dict)

    def inspect(self) -> dict[str, Any]:
        state: dict[str, Any] = {
            "Status": self.state,
            "Running": self.state == "running",
            "ExitCode": 0 if self.state != "exited" else 1,
        }
        if self.healthcheck is not None and self.health is not None:
            state["Health"] = {"Status": self.health}
        return {
            "Id": self.id,
            "Name": "/" + self.name,
            "Created": f"2026-12-05T10:00:{self.created % 60:02d}Z",
            "State": state,
            "Config": {
                "Hostname": self.id[:12],
                "Image": self.image,
                "Env": list(self.env),
                "Cmd": self.cmd,
                "Entrypoint": None,
                "Labels": dict(self.labels),
                "Healthcheck": copy.deepcopy(self.healthcheck),
                "ExposedPorts": copy.deepcopy(self.exposed_ports) or None,
            },
            "HostConfig": copy.deepcopy(self.host_config),
            "NetworkSettings": {
                "Networks": {
                    net: {"Aliases": list(aliases), "NetworkID": f"net-{net}"}
                    for net, aliases in self.networks.items()
                }
            },
        }

    def summary(self) -> dict[str, Any]:
        return {
            "Id": self.id,
            "Names": ["/" + self.name],
            "Image": self.image,
            "Labels": dict(self.labels),
            "State": self.state,
            "Created": self.created,
        }


def _error(status: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"message": message})


class FakeDocker:
    """In-memory Docker Engine: containers, networks, images. Records every request."""

    def __init__(self) -> None:
        self.containers: dict[str, FakeContainer] = {}
        self.images: set[str] = {"shoplite:v1", "shoplite:v2"}
        # The images' own ENV (Docker also lists it in each container's Config.Env).
        self.image_envs: dict[str, list[str]] = {
            "shoplite:v1": ["VERSION=v1", "BUG_MODE=none"],
            "shoplite:v2": ["VERSION=v2", "BUG_MODE=slow_query_and_500s"],
        }
        self.unhealthy_images: set[str] = set()
        self.calls: list[tuple[str, str, dict[str, str], Any]] = []
        self._seq = 0
        self.transport = httpx.MockTransport(self.handler)

    # ---- setup helpers ----
    def add(
        self,
        name: str,
        service: str,
        *,
        managed: bool = True,
        image: str = "shoplite:v1",
        memory: int = 256 * MIB,
        state: str = "running",
        networks: dict[str, list[str]] | None = None,
        ports: dict[str, Any] | None = None,
    ) -> FakeContainer:
        self._seq += 1
        labels = {
            "sentinel.service": service,
            "com.docker.compose.project": "sentinel",
            "com.docker.compose.service": service,
            "com.docker.compose.container-number": name.rsplit("-", 1)[-1],
        }
        if managed:
            labels["sentinel.managed"] = "true"
            labels["sentinel.version"] = image.split(":")[-1]
        host_config: dict[str, Any] = {
            "Memory": memory,
            "MemorySwap": memory,
            "NanoCpus": 500_000_000,
            "RestartPolicy": {"Name": "no", "MaximumRetryCount": 0},
            "LogConfig": {"Type": "json-file", "Config": {"max-size": "10m"}},
            "NetworkMode": next(iter(networks or {"shopnet": []})),
        }
        if ports:
            host_config["PortBindings"] = ports
        container = FakeContainer(
            id=f"{self._seq:02d}" + "a" * 62,
            name=name,
            image=image,
            labels=labels,
            env=[f"SERVICE_NAME={service}", "SHOP_ADMIN_TOKEN=x", "LOG_LEVEL=INFO"],
            cmd=None,
            healthcheck=copy.deepcopy(SHOPLITE_HEALTHCHECK) if managed else None,
            host_config=host_config,
            networks=networks or {"shopnet": [name, service]},
            created=1000 + self._seq,
            state=state,
            health="healthy" if state == "running" else None,
            exposed_ports={"8001/tcp": {}},
        )
        self.containers[container.id] = container
        return container

    def by_service(self, service: str) -> list[FakeContainer]:
        return sorted(
            (c for c in self.containers.values() if c.labels.get("sentinel.service") == service),
            key=lambda c: c.name,
        )

    def by_name(self, name: str) -> FakeContainer:
        return next(c for c in self.containers.values() if c.name == name)

    def mutations(self) -> list[tuple[str, str]]:
        return [(m, p) for m, p, _, _ in self.calls if m != "GET"]

    def count(self, method: str, suffix: str) -> int:
        return sum(1 for m, p, _, _ in self.calls if m == method and p.endswith(suffix))

    # ---- request handling ----
    def _resolve(self, ref: str) -> FakeContainer | None:
        if ref in self.containers:
            return self.containers[ref]
        return next((c for c in self.containers.values() if c.name == ref), None)

    def _health_after_start(self, c: FakeContainer) -> None:
        c.state = "running"
        if c.healthcheck is not None:
            c.health = "unhealthy" if c.image in self.unhealthy_images else "healthy"

    async def handler(self, request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0)  # let concurrent requests interleave
        path = request.url.path
        params = dict(request.url.params)
        body: dict[str, Any] = json.loads(request.content) if request.content else {}
        self.calls.append((request.method, path, params, body or None))
        method = request.method

        if method == "GET" and path == "/containers/json":
            wanted = json.loads(params.get("filters", "{}")).get("label", [])
            out = []
            for cand in sorted(self.containers.values(), key=lambda x: x.created):
                ok = True
                for item in wanted:
                    k, sep, v = item.partition("=")
                    if k not in cand.labels or (sep and cand.labels[k] != v):
                        ok = False
                if ok:
                    out.append(cand.summary())
            return httpx.Response(200, json=out)

        if m := re.fullmatch(r"/images/(.+)/json", path):
            if m.group(1) in self.images:
                env = self.image_envs.get(m.group(1), [])
                return httpx.Response(
                    200, json={"Id": "sha256:x", "RepoTags": [m.group(1)], "Config": {"Env": env}}
                )
            return _error(404, f"No such image: {m.group(1)}")

        if method == "POST" and path == "/containers/create":
            return self._create(params.get("name", ""), body)

        if m := re.fullmatch(r"/networks/([^/]+)/connect", path):
            target = self._resolve(str(body.get("Container")))
            if target is None:
                return _error(404, "no such container")
            aliases = (body.get("EndpointConfig") or {}).get("Aliases") or []
            target.networks[m.group(1)] = list(aliases)
            return httpx.Response(200)

        m = re.fullmatch(r"/containers/([^/]+)(?:/([a-z]+))?", path)
        if m is None:
            return _error(404, "page not found")
        c = self._resolve(m.group(1))
        if c is None:
            return _error(404, f"No such container: {m.group(1)}")
        op = m.group(2)
        if method == "GET" and op == "json":
            return httpx.Response(200, json=c.inspect())
        if method == "DELETE" and op is None:
            del self.containers[c.id]
            return httpx.Response(204)
        if method == "POST" and op in ("restart", "start"):
            self._health_after_start(c)
            return httpx.Response(204)
        if method == "POST" and op == "stop":
            c.state = "exited"
            c.health = None
            return httpx.Response(204)
        if method == "POST" and op == "rename":
            new = params["name"]
            if any(o.name == new for o in self.containers.values()):
                return _error(409, "name in use")
            c.name = new
            return httpx.Response(204)
        if method == "POST" and op == "update":
            c.host_config["Memory"] = body["Memory"]
            c.host_config["MemorySwap"] = body["MemorySwap"]
            return httpx.Response(200, json={"Warnings": []})
        return _error(400, f"unsupported {method} {path}")

    def _create(self, name: str, body: dict[str, Any]) -> httpx.Response:
        if any(c.name == name for c in self.containers.values()):
            return _error(409, f"Conflict. The container name /{name} is already in use")
        if body.get("Image") not in self.images:
            return _error(404, f"No such image: {body.get('Image')}")
        self._seq += 1
        endpoints = (body.get("NetworkingConfig") or {}).get("EndpointsConfig") or {}
        container = FakeContainer(
            id=f"{self._seq:02d}" + "b" * 62,
            name=name,
            image=body["Image"],
            labels=dict(body.get("Labels") or {}),
            env=list(body.get("Env") or []),
            cmd=body.get("Cmd"),
            healthcheck=body.get("Healthcheck"),
            host_config=dict(body.get("HostConfig") or {}),
            networks={net: list(ep.get("Aliases") or []) for net, ep in endpoints.items()},
            created=1000 + self._seq,
            state="created",
            health=None,
            exposed_ports=dict(body.get("ExposedPorts") or {}),
        )
        self.containers[container.id] = container
        return httpx.Response(201, json={"Id": container.id, "Warnings": []})


class FakeShopAdmin:
    """ShopLite `/admin/circuit` on every service, keyed by URL host (= service name)."""

    CALL_GRAPH: ClassVar[dict[str, list[str]]] = {
        "gateway": ["inventory", "orders"],
        "orders": ["inventory", "payments"],
        "payments": [],
        "inventory": [],
    }

    def __init__(self, token: str) -> None:
        self.token = token
        self.breakers = {
            svc: {t: "closed" for t in targets} for svc, targets in self.CALL_GRAPH.items()
        }
        self.calls: list[tuple[str, str, str, Any, str | None]] = []
        self.down: set[str] = set()
        self.transport = httpx.MockTransport(self.handler)

    def handler(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        body: dict[str, Any] = json.loads(request.content) if request.content else {}
        token = request.headers.get("x-admin-token")
        self.calls.append((request.method, host, request.url.path, body, token))
        if host in self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if token != self.token:
            return httpx.Response(401, json={"detail": "invalid admin token"})
        breakers = self.breakers[host]
        if request.method == "GET" and request.url.path == "/admin/circuit":
            return httpx.Response(200, json=breakers)
        m = re.fullmatch(r"/admin/circuit/([^/]+)", request.url.path)
        if request.method == "POST" and m:
            target = m.group(1)
            if target not in breakers:
                return httpx.Response(404, json={"detail": "not a downstream"})
            breakers[target] = "open" if body["state"] == "open" else "closed"
            return httpx.Response(200, json={"target": target, "state": breakers[target]})
        return httpx.Response(404, json={"detail": "not found"})

    def posts(self) -> list[tuple[str, str, Any, str | None]]:
        return [(h, p, b, t) for m, h, p, b, t in self.calls if m == "POST"]


class FakeRedis:
    """A tiny RESP server: AUTH, SELECT, DBSIZE, FLUSHDB."""

    def __init__(self, keys: int = 0) -> None:
        self.keys = keys
        self.commands: list[list[str]] = []
        self.port = 0
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                header = await reader.readline()
                if not header:
                    break
                n = int(header[1:].strip())
                args: list[str] = []
                for _ in range(n):
                    size = int((await reader.readline())[1:].strip())
                    args.append((await reader.readexactly(size + 2))[:-2].decode())
                self.commands.append(args)
                writer.write(self._reply(args))
                await writer.drain()
        finally:
            writer.close()

    def _reply(self, args: list[str]) -> bytes:
        cmd = args[0].upper()
        if cmd in ("AUTH", "SELECT"):
            return b"+OK\r\n"
        if cmd == "DBSIZE":
            return b":%d\r\n" % self.keys
        if cmd == "FLUSHDB":
            self.keys = 0
            return b"+OK\r\n"
        return b"-ERR unknown command\r\n"
