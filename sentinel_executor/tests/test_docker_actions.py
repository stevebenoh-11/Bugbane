"""Docker-backed actions against the stateful fake Engine API (D-009 wiring, caps, rollback)."""

from __future__ import annotations

import re
from typing import Any

import httpx
import pytest

from sentinel_executor.adapters.docker_adapter import DockerAdapter, clone_spec
from sentinel_executor.errors import UnmanagedTarget
from sentinel_executor.tests.fakes import MIB, FakeContainer, FakeDocker
from sentinel_executor.tests.helpers import TicketFactory, signed, stack

pytestmark = pytest.mark.unit
GIB = 1024 * MIB


async def execute(
    client: httpx.AsyncClient, tickets: TicketFactory, action: str, params: dict[str, Any]
) -> httpx.Response:
    return await client.post("/execute", json=signed(tickets(action, params)))


def wiring(c: FakeContainer) -> dict[str, Any]:
    """Everything a recreate must keep, minus what differs per container by design."""
    host = {k: v for k, v in c.host_config.items() if k != "NetworkMode"}
    return {
        "env": c.env,
        "cmd": c.cmd,
        "healthcheck": c.healthcheck,
        "host_config": host,
        "networks": {
            net: [a for a in aliases if a != c.name] for net, aliases in c.networks.items()
        },
        "exposed_ports": c.exposed_ports,
    }


# ---------- restart ----------
async def test_restart_restarts_every_replica_and_waits_healthy(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    docker.add("sentinel-orders-2", "orders", state="exited")

    resp = await execute(client, tickets, "restart_service", {"service": "orders"})

    assert resp.json()["status"] == "succeeded"
    assert resp.json()["result"] == {"containers": ["sentinel-orders-1", "sentinel-orders-2"]}
    assert all(c.state == "running" for c in docker.by_service("orders"))
    restarts = [(p, q) for m, p, q, _ in docker.calls if p.endswith("/restart")]
    assert len(restarts) == 2
    assert all(q == {"t": "10"} for _, q in restarts)


async def test_restart_reports_failure_when_container_stays_unhealthy(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    docker.unhealthy_images.add("shoplite:v1")

    resp = await execute(client, tickets, "restart_service", {"service": "payments"})

    body = resp.json()
    assert body["status"] == "failed"
    assert "not healthy" in body["error"]
    assert body["result"] == {"containers": ["sentinel-payments-1"]}


async def test_unknown_service_fails_without_touching_anything(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    resp = await execute(client, tickets, "restart_service", {"service": "billing"})

    assert resp.json()["status"] == "failed"
    assert docker.mutations() == []


# ---------- blast-radius guard ----------
async def test_adapter_refuses_operations_on_unmanaged_containers(docker: FakeDocker) -> None:
    redis = docker.by_service("redis")[0]
    async with httpx.AsyncClient(transport=docker.transport, base_url="http://docker") as http:
        adapter = DockerAdapter(http)
        for op in (adapter.restart, adapter.stop, adapter.start, adapter.remove):
            with pytest.raises(UnmanagedTarget):
                await op(redis.id)
        with pytest.raises(UnmanagedTarget):
            await adapter.update_memory(redis.id, GIB)
        with pytest.raises(UnmanagedTarget):
            await adapter.clone_container((redis.inspect()), "evil")

    assert docker.mutations() == []


async def test_container_whose_label_disappears_is_refused_with_403(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    orders = docker.by_service("orders")[0]
    real_inspect = orders.inspect

    def unmanaged_inspect() -> dict[str, Any]:
        info = real_inspect()
        info["Config"]["Labels"].pop("sentinel.managed")
        return info

    orders.inspect = unmanaged_inspect  # type: ignore[method-assign]

    resp = await execute(client, tickets, "restart_service", {"service": "orders"})

    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "unmanaged_target"
    assert docker.mutations() == []


# ---------- scale ----------
async def test_scale_out_clone_keeps_networks_aliases_labels_env_and_limits(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    source = docker.by_service("orders")[0]
    source.networks["sentinelnet"] = ["sentinel-orders-1", "orders-internal"]

    resp = await execute(client, tickets, "scale_out", {"service": "orders"})

    body = resp.json()
    assert body["status"] == "succeeded", body
    assert body["result"] == {
        "container": "sentinel-orders-2",
        "cloned_from": "sentinel-orders-1",
        "replicas_before": 1,
        "replicas_after": 2,
    }
    clone = docker.by_name("sentinel-orders-2")
    assert clone.state == "running"
    assert clone.image == source.image
    assert clone.networks == {"sentinelnet": ["orders-internal"], "shopnet": ["orders"]}
    assert clone.env == source.env
    assert clone.healthcheck == source.healthcheck
    assert clone.host_config["Memory"] == source.host_config["Memory"]
    assert clone.host_config["MemorySwap"] == source.host_config["MemorySwap"]
    assert clone.host_config["NanoCpus"] == source.host_config["NanoCpus"]
    assert clone.host_config["RestartPolicy"] == source.host_config["RestartPolicy"]
    expected_labels = {**source.labels, "com.docker.compose.container-number": "2"}
    assert clone.labels == expected_labels
    assert clone.labels["sentinel.managed"] == "true"
    connects = [b for m, p, _, b in docker.calls if p.endswith("/connect")]
    assert connects == [
        {"Container": clone.id, "EndpointConfig": {"Aliases": ["orders"]}},
    ]


async def test_scale_out_of_gateway_does_not_copy_the_host_port(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    resp = await execute(client, tickets, "scale_out", {"service": "gateway"})

    assert resp.json()["status"] == "succeeded"
    assert "PortBindings" not in docker.by_name("sentinel-gateway-2").host_config


async def test_scale_out_is_capped_at_four_replicas(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    for _ in range(3):
        resp = await execute(client, tickets, "scale_out", {"service": "orders"})
        assert resp.json()["status"] == "succeeded"

    refused = await execute(client, tickets, "scale_out", {"service": "orders"})

    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "validation_error"
    assert refused.json()["error"]["details"]["max"] == 4
    assert [c.name for c in docker.by_service("orders")] == [
        "sentinel-orders-1",
        "sentinel-orders-2",
        "sentinel-orders-3",
        "sentinel-orders-4",
    ]


async def test_scale_out_removes_a_replica_that_never_gets_healthy(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    docker.unhealthy_images.add("shoplite:v1")

    resp = await execute(client, tickets, "scale_out", {"service": "orders"})

    assert resp.json()["status"] == "failed"
    assert [c.name for c in docker.by_service("orders")] == ["sentinel-orders-1"]


async def test_scale_in_removes_newest_replica_and_keeps_one(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    docker.add("sentinel-orders-3", "orders")
    docker.add("sentinel-orders-2", "orders")

    first = await execute(client, tickets, "scale_in", {"service": "orders"})
    second = await execute(client, tickets, "scale_in", {"service": "orders"})
    refused = await execute(client, tickets, "scale_in", {"service": "orders"})

    assert first.json()["result"]["container"] == "sentinel-orders-3"
    assert second.json()["result"]["container"] == "sentinel-orders-2"
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "validation_error"
    assert [c.name for c in docker.by_service("orders")] == ["sentinel-orders-1"]


# ---------- memory ----------
async def test_increase_memory_adds_half_live_with_swap_equal(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    orders = docker.by_service("orders")[0]
    created_before = len(docker.containers)

    resp = await execute(client, tickets, "increase_memory_limit", {"service": "orders"})

    body = resp.json()
    assert body["status"] == "succeeded"
    assert body["result"]["memory_before_bytes"] == 256 * MIB
    assert body["result"]["memory_after_bytes"] == 384 * MIB
    assert orders.host_config["Memory"] == 384 * MIB
    assert orders.host_config["MemorySwap"] == 384 * MIB
    assert len(docker.containers) == created_before  # live update, no recreate
    assert orders.state == "running"


async def test_increase_memory_is_capped_at_one_gib(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    orders = docker.by_service("orders")[0]
    orders.host_config["Memory"] = orders.host_config["MemorySwap"] = 800 * MIB

    capped = await execute(client, tickets, "increase_memory_limit", {"service": "orders"})
    refused = await execute(client, tickets, "increase_memory_limit", {"service": "orders"})

    assert capped.json()["result"]["memory_after_bytes"] == GIB
    assert orders.host_config["Memory"] == GIB
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "validation_error"


# ---------- rollback / deploy ----------
async def test_rollback_drops_the_old_images_env_so_the_new_image_applies_its_own(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    """Regression (Phase 6 S8): Docker lists image ENV in Config.Env; cloning it pinned
    BUG_MODE=slow_query_and_500s from v2 onto the rolled-back v1 container."""
    old = docker.by_service("payments")[0]
    old.image = "shoplite:v2"
    old.labels["sentinel.version"] = "v2"
    old.env = [*old.env, "VERSION=v2", "BUG_MODE=slow_query_and_500s", "EXTRA=kept"]

    resp = await execute(
        client, tickets, "rollback_deployment", {"service": "payments", "target_version": "v1"}
    )

    assert resp.json()["status"] == "succeeded", resp.json()
    [new] = docker.by_service("payments")
    assert new.image == "shoplite:v1"
    assert "BUG_MODE=slow_query_and_500s" not in new.env
    assert "VERSION=v2" not in new.env
    assert "EXTRA=kept" in new.env and "SERVICE_NAME=payments" in new.env


def test_clone_spec_keeps_env_when_the_image_is_unchanged() -> None:
    info = stack().by_service("orders")[0].inspect()
    info["Config"]["Env"] = [*info["Config"]["Env"], "BUG_MODE=none"]
    same = clone_spec(info, old_image_env=["BUG_MODE=none"])
    assert "BUG_MODE=none" in same["Env"]


async def test_rollback_recreates_with_same_wiring_and_only_image_and_version_changed(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    old = docker.by_service("gateway")[0]
    old.image = "shoplite:v2"
    old.labels["sentinel.version"] = "v2"
    before = wiring(old)
    old_labels = dict(old.labels)

    resp = await execute(
        client, tickets, "rollback_deployment", {"service": "gateway", "target_version": "v1"}
    )

    body = resp.json()
    assert body["status"] == "succeeded", body
    assert body["result"]["previous_versions"] == ["v2"]
    assert body["result"]["containers"] == ["sentinel-gateway-1"]
    [new] = docker.by_service("gateway")
    assert new.id != old.id
    assert old.id not in docker.containers  # old container removed after the new one is healthy
    assert new.name == "sentinel-gateway-1"
    assert new.state == "running"
    assert new.image == "shoplite:v1"
    stamp = new.labels.pop("sentinel.deployed_at")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", stamp)
    assert new.labels == {**old_labels, "sentinel.version": "v1"}
    assert wiring(new) == before
    assert new.host_config["PortBindings"] == old.host_config["PortBindings"]


def test_clone_spec_drops_old_image_labels_only_when_the_image_changes() -> None:
    source = stack().by_service("orders")[0]
    source.labels["org.opencontainers.image.version"] = "v1"
    info = source.inspect()

    same = clone_spec(info)
    upgraded = clone_spec(info, image="shoplite:v2", label_overrides={"sentinel.version": "v2"})

    assert same["Labels"]["org.opencontainers.image.version"] == "v1"
    assert "org.opencontainers.image.version" not in upgraded["Labels"]
    assert upgraded["Labels"]["sentinel.version"] == "v2"
    assert upgraded["Labels"]["sentinel.managed"] == "true"


async def test_rollback_restores_old_container_when_new_one_is_unhealthy(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    docker.add("sentinel-orders-2", "orders")
    olds = {c.id: c.name for c in docker.by_service("orders")}
    docker.unhealthy_images.add("shoplite:v2")

    resp = await execute(client, tickets, "deploy", {"service": "orders", "version": "v2"})

    body = resp.json()
    assert body["status"] == "failed"
    assert "unhealthy" in body["error"]
    assert "restored" in body["error"]
    after = docker.by_service("orders")
    assert {c.id: c.name for c in after} == olds
    assert all(c.state == "running" and c.image == "shoplite:v1" for c in after)
    assert not any(c.image == "shoplite:v2" for c in docker.containers.values())


async def test_rollback_to_missing_image_fails_without_changes(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    resp = await execute(
        client, tickets, "rollback_deployment", {"service": "orders", "target_version": "v9"}
    )

    body = resp.json()
    assert body["status"] == "failed"
    assert body["error"] == "image shoplite:v9 does not exist locally; nothing changed"
    assert docker.mutations() == []


async def test_deploy_upgrades_every_replica(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    docker.add("sentinel-orders-2", "orders")

    resp = await execute(client, tickets, "deploy", {"service": "orders", "version": "v2"})

    assert resp.json()["status"] == "succeeded"
    after = docker.by_service("orders")
    assert [c.name for c in after] == ["sentinel-orders-1", "sentinel-orders-2"]
    assert all(c.image == "shoplite:v2" for c in after)
    assert all(c.labels["sentinel.version"] == "v2" for c in after)
    assert all(c.networks == {"shopnet": ["orders"]} for c in after)


async def test_deploy_stamps_a_backdated_deploy_time_and_rollback_replaces_it(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    params = {"service": "payments", "version": "v2", "deployed_at": "2026-12-05T09:30:00Z"}
    resp = await execute(client, tickets, "deploy", params)
    assert resp.json()["status"] == "succeeded"
    [c] = docker.by_service("payments")
    assert c.labels["sentinel.deployed_at"] == "2026-12-05T09:30:00Z"

    # A clone copies every label: the rollback must not inherit the old deploy time.
    resp = await execute(
        client, tickets, "rollback_deployment", {"service": "payments", "target_version": "v1"}
    )
    assert resp.json()["status"] == "succeeded"
    [c] = docker.by_service("payments")
    assert c.labels["sentinel.version"] == "v1"
    assert c.labels["sentinel.deployed_at"] != "2026-12-05T09:30:00Z"

    bad = {"service": "payments", "version": "v2", "deployed_at": "yesterday; rm -rf"}
    resp = await execute(client, tickets, "deploy", bad)
    assert resp.status_code == 422 or resp.json()["status"] != "succeeded"


async def test_rollback_simulation_warns_about_a_missing_image(
    client: httpx.AsyncClient, tickets: TicketFactory, docker: FakeDocker
) -> None:
    ticket = tickets("rollback_deployment", {"service": "orders", "target_version": "v9"})

    resp = await client.post("/simulate", json=signed(ticket))

    body = resp.json()
    assert body["changes"] == [
        {
            "target": "sentinel-orders-1",
            "field": "image",
            "before": "shoplite:v1",
            "after": "shoplite:v9",
        },
        {"target": "sentinel-orders-1", "field": "sentinel.version", "before": "v1", "after": "v9"},
    ]
    assert body["warnings"] == ["image shoplite:v9 does not exist locally; execution would fail"]
