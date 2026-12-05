"""Docker Engine API adapter with write access (async httpx, D-032 style; unversioned paths).

Blast-radius guard (BUILD_PLAN 6.1, D-033): containers are only ever found through the label
query `sentinel.service=<svc>` AND `sentinel.managed=true`, and every operation re-inspects its
target and refuses (`UnmanagedTarget`, 403) unless it carries `sentinel.managed=true`.

`clone_container` implements D-009: the new container keeps the source's env, labels,
healthcheck, command, limits, restart policy and every network with its aliases; callers change
only the field their action targets.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import httpx

from sentinel_executor.errors import DockerError, UnmanagedTarget

SERVICE_LABEL: Final = "sentinel.service"
MANAGED_LABEL: Final = "sentinel.managed"
VERSION_LABEL: Final = "sentinel.version"
DEPLOYED_AT_LABEL: Final = "sentinel.deployed_at"
COMPOSE_NUMBER_LABEL: Final = "com.docker.compose.container-number"
_REF_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_IMAGE_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,255}$")  # repo[:tag][@digest]
_STOP_TIMEOUT_S: Final = 10
_IMAGE_LABEL_PREFIX: Final = "org.opencontainers.image."
# HostConfig fields copied verbatim to a clone (resource limits, restart policy, runtime options).
_HOST_CONFIG_FIELDS: Final = (
    "Memory",
    "MemorySwap",
    "MemoryReservation",
    "NanoCpus",
    "CpuShares",
    "CpuQuota",
    "CpuPeriod",
    "CpusetCpus",
    "PidsLimit",
    "RestartPolicy",
    "LogConfig",
    "Init",
    "CapAdd",
    "CapDrop",
    "SecurityOpt",
    "ReadonlyRootfs",
    "Tmpfs",
    "Binds",
    "Mounts",
    "ExtraHosts",
    "Dns",
    "DnsSearch",
    "DnsOptions",
    "ShmSize",
    "Ulimits",
)
_CONFIG_FIELDS: Final = (
    "Env",
    "Cmd",
    "Entrypoint",
    "Healthcheck",
    "ExposedPorts",
    "WorkingDir",
    "User",
    "StopSignal",
    "StopTimeout",
)


@dataclass(frozen=True, slots=True)
class ContainerRef:
    """One container from the label query."""

    id: str
    name: str
    state: str  # running | exited | created | paused | restarting | dead
    labels: Mapping[str, str]
    created: int  # unix seconds

    @property
    def running(self) -> bool:
        return self.state == "running"


def _obj(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _ref(value: str) -> str:
    if not _REF_RE.match(value):
        raise DockerError(f"invalid container or network reference {value!r}")
    return value


def container_name(info: Mapping[str, Any]) -> str:
    return str(info.get("Name", "")).lstrip("/")


def labels_of(info: Mapping[str, Any]) -> dict[str, str]:
    raw = _obj(_obj(info.get("Config")).get("Labels"))
    return {str(k): str(v) for k, v in raw.items()}


def is_managed(labels: Mapping[str, str]) -> bool:
    return labels.get(MANAGED_LABEL) == "true"


def networks_of(info: Mapping[str, Any]) -> dict[str, list[str]]:
    """Network name -> aliases, minus the per-container ones Docker adds (name, short id)."""
    own = {container_name(info), str(info.get("Id", ""))[:12]}
    nets = _obj(_obj(info.get("NetworkSettings")).get("Networks"))
    out: dict[str, list[str]] = {}
    for net, endpoint in sorted(nets.items()):
        aliases = _obj(endpoint).get("Aliases") or []
        out[str(net)] = [str(a) for a in aliases if str(a) not in own]
    return out


class DockerAdapter:
    def __init__(self, client: httpx.AsyncClient, request_timeout_s: float = 30.0) -> None:
        self._client = client
        self._timeout = httpx.Timeout(request_timeout_s)

    # ---- transport ----
    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        body: Any = None,
        ok: tuple[int, ...] = (200, 201, 204, 304),
    ) -> httpx.Response:
        try:
            resp = await self._client.request(
                method, path, params=params, json=body, timeout=self._timeout
            )
        except httpx.HTTPError as exc:
            raise DockerError(f"{method} {path} failed: {type(exc).__name__}") from exc
        if resp.status_code not in ok:
            raise DockerError(
                f"{method} {path} returned HTTP {resp.status_code}: {_docker_message(resp)}"
            )
        return resp

    async def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        resp = await self._request(method, path, **kwargs)
        try:
            return resp.json()
        except ValueError as exc:
            raise DockerError(f"{method} {path} returned invalid JSON") from exc

    # ---- queries ----
    async def _list(self, labels: list[str]) -> list[ContainerRef]:
        params = {"all": "1", "filters": json.dumps({"label": labels})}
        body = await self._json("GET", "/containers/json", params=params)
        if not isinstance(body, list):
            raise DockerError("container list is not a JSON array")
        refs: list[ContainerRef] = []
        for item in body:
            c = _obj(item)
            names = c.get("Names") or [""]
            refs.append(
                ContainerRef(
                    id=str(c.get("Id", "")),
                    name=str(names[0]).lstrip("/"),
                    state=str(c.get("State", "")),
                    labels={str(k): str(v) for k, v in _obj(c.get("Labels")).items()},
                    created=int(c.get("Created", 0) or 0),
                )
            )
        return refs

    async def managed_containers(self, service: str) -> list[ContainerRef]:
        """Managed containers of a service (running and stopped), oldest name number first.

        Raises `UnmanagedTarget` when the service exists but none of its containers is managed
        (e.g. `redis`, `shop-db`); returns [] when no container has the service label at all.
        """
        refs = await self._list([f"{SERVICE_LABEL}={service}", f"{MANAGED_LABEL}=true"])
        managed = [
            r for r in refs if is_managed(r.labels) and r.labels.get(SERVICE_LABEL) == service
        ]
        if not managed:
            any_refs = await self._list([f"{SERVICE_LABEL}={service}"])
            if any_refs:
                raise UnmanagedTarget(
                    f"service {service!r} has no container labelled {MANAGED_LABEL}=true",
                    {"service": service},
                )
        return sorted(managed, key=replica_sort_key)

    async def inspect(self, ref: str) -> dict[str, Any]:
        body = await self._json("GET", f"/containers/{_ref(ref)}/json")
        if not isinstance(body, dict):
            raise DockerError("inspect result is not a JSON object")
        return body

    async def inspect_managed(self, ref: str) -> dict[str, Any]:
        """Inspect and enforce the blast-radius guard."""
        info = await self.inspect(ref)
        if not is_managed(labels_of(info)):
            raise UnmanagedTarget(
                f"container {container_name(info) or ref!r} is not labelled {MANAGED_LABEL}=true",
                {"container": container_name(info) or ref},
            )
        return info

    async def image_exists(self, image: str) -> bool:
        resp = await self._request("GET", f"/images/{image}/json", ok=(200, 404))
        return resp.status_code == 200

    # ---- operations (each re-checks the managed label first) ----
    async def restart(self, ref: str) -> None:
        await self.inspect_managed(ref)
        await self._request(
            "POST", f"/containers/{_ref(ref)}/restart", params={"t": str(_STOP_TIMEOUT_S)}
        )

    async def start(self, ref: str) -> None:
        await self.inspect_managed(ref)
        await self._request("POST", f"/containers/{_ref(ref)}/start")

    async def stop(self, ref: str) -> None:
        await self.inspect_managed(ref)
        await self._request(
            "POST", f"/containers/{_ref(ref)}/stop", params={"t": str(_STOP_TIMEOUT_S)}
        )

    async def rename(self, ref: str, new_name: str) -> None:
        await self.inspect_managed(ref)
        await self._request(
            "POST", f"/containers/{_ref(ref)}/rename", params={"name": _ref(new_name)}
        )

    async def remove(self, ref: str) -> None:
        await self.inspect_managed(ref)
        await self._request("DELETE", f"/containers/{_ref(ref)}", params={"force": "true"})

    async def update_memory(self, ref: str, memory_bytes: int) -> None:
        """Live limit change, no recreate. MemorySwap = Memory: no swap."""
        await self.inspect_managed(ref)
        await self._request(
            "POST",
            f"/containers/{_ref(ref)}/update",
            body={"Memory": memory_bytes, "MemorySwap": memory_bytes},
        )

    async def image_env(self, image: str) -> list[str]:
        """The image's own `ENV` entries (`KEY=value`); [] when the image cannot be inspected."""
        if not _IMAGE_RE.match(image) or ".." in image:
            return []
        try:
            info = await self._json("GET", f"/images/{image}/json")
        except DockerError:
            return []
        env = _obj(_obj(info).get("Config")).get("Env")
        return [str(e) for e in env] if isinstance(env, list) else []

    async def clone_container(
        self,
        source: Mapping[str, Any],
        name: str,
        *,
        image: str | None = None,
        label_overrides: Mapping[str, str] | None = None,
        keep_port_bindings: bool = True,
    ) -> str:
        """Create (not start) a copy of `source` (an inspect result of a managed container).

        Returns the new container id. Every network of the source is attached with its aliases:
        the first at create time, the others through /networks/{net}/connect.
        """
        if not is_managed(labels_of(source)):
            raise UnmanagedTarget(
                f"container {container_name(source)!r} is not labelled {MANAGED_LABEL}=true",
                {"container": container_name(source)},
            )
        old_image = _obj(source.get("Config")).get("Image")
        old_env: list[str] = []
        if image is not None and isinstance(old_image, str) and image != old_image:
            old_env = await self.image_env(old_image)
        body = clone_spec(
            source,
            image=image,
            label_overrides=label_overrides,
            keep_port_bindings=keep_port_bindings,
            old_image_env=old_env,
        )
        networks = networks_of(source)
        net_names = list(networks)
        if net_names:
            first = net_names[0]
            body["HostConfig"]["NetworkMode"] = first
            body["NetworkingConfig"] = {"EndpointsConfig": {first: {"Aliases": networks[first]}}}
        created = await self._json(
            "POST", "/containers/create", params={"name": _ref(name)}, body=body
        )
        new_id = str(_obj(created).get("Id", ""))
        if not new_id:
            raise DockerError("container create returned no Id")
        try:
            for net in net_names[1:]:
                await self._request(
                    "POST",
                    f"/networks/{_ref(net)}/connect",
                    body={"Container": new_id, "EndpointConfig": {"Aliases": networks[net]}},
                )
        except DockerError:
            await self._request("DELETE", f"/containers/{new_id}", params={"force": "true"})
            raise
        return new_id

    async def wait_healthy(self, ref: str, timeout_s: float, poll_s: float = 1.0) -> str | None:
        """Wait until the container is healthy (or running, without a healthcheck).

        Returns None on success, else the reason it is not healthy.
        """
        deadline = time.monotonic() + timeout_s
        last = "unknown"
        while True:
            info = await self.inspect(ref)
            state = _obj(info.get("State"))
            status = str(state.get("Status", ""))
            health = _obj(state.get("Health"))
            if status in ("exited", "dead"):
                return f"container {status} (exit code {state.get('ExitCode')})"
            if status == "running":
                if not health:
                    return None
                last = str(health.get("Status", "unknown"))
                if last == "healthy":
                    return None
                if last == "unhealthy":
                    return "healthcheck reports unhealthy"
            else:
                last = status or "unknown"
            if time.monotonic() >= deadline:
                return f"not healthy after {timeout_s:g}s (last status: {last})"
            await asyncio.sleep(poll_s)


def clone_spec(
    source: Mapping[str, Any],
    *,
    image: str | None = None,
    label_overrides: Mapping[str, str] | None = None,
    keep_port_bindings: bool = True,
    old_image_env: Sequence[str] = (),
) -> dict[str, Any]:
    """The /containers/create body for a copy of `source` (networks are added by the caller).

    On an image change, `old_image_env` (the old image's own `ENV` entries) is dropped from the
    copied env: Docker reports image ENV inside the container's `Config.Env`, and carrying it over
    would pin the old image's settings (e.g. ShopLite v2's `BUG_MODE`) onto the new image."""
    cfg = _obj(source.get("Config"))
    host = _obj(source.get("HostConfig"))
    body: dict[str, Any] = {"Image": image or cfg.get("Image")}
    for key in _CONFIG_FIELDS:
        if cfg.get(key) is not None:
            body[key] = cfg[key]
    labels = labels_of(source)
    if image is not None and image != cfg.get("Image"):
        # Labels baked into the old image would mask the new image's own (e.g. its version).
        labels = {k: v for k, v in labels.items() if not k.startswith(_IMAGE_LABEL_PREFIX)}
        inherited = set(old_image_env)
        if inherited and isinstance(body.get("Env"), list):
            body["Env"] = [e for e in body["Env"] if e not in inherited]
    body["Labels"] = {**labels, **(label_overrides or {})}
    host_config: dict[str, Any] = {
        key: host[key] for key in _HOST_CONFIG_FIELDS if host.get(key) is not None
    }
    if keep_port_bindings and host.get("PortBindings"):
        host_config["PortBindings"] = host["PortBindings"]
    body["HostConfig"] = host_config
    return body


def replica_number(ref: ContainerRef) -> int:
    """`sentinel-orders-3` -> 3 (0 when the name has no trailing number)."""
    match = re.search(r"-(\d+)$", ref.name)
    return int(match.group(1)) if match else 0


def replica_sort_key(ref: ContainerRef) -> tuple[int, int, str]:
    return (replica_number(ref), ref.created, ref.name)


def _docker_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:200]
    return str(_obj(body).get("message", ""))[:200]
