import pytest

from shoplite.testing import build_shop, metric_value

REQUIRED_FAMILIES = [
    "http_requests_total",
    "http_request_duration_seconds_bucket",
    "http_requests_in_flight",
    "http_client_requests_total",
    "dependency_calls_total",
    "db_pool_in_use",
    "db_pool_size",
    "log_messages_total",
    "shoplite_chaos_active",
    "shoplite_build_info",
    "process_resident_memory_bytes",
    "process_cpu_seconds_total",
]


@pytest.mark.unit
async def test_metrics_endpoint_exposes_every_required_family() -> None:
    shop = build_shop()
    async with shop.client("gateway") as gateway:
        await gateway.post("/api/checkout", json={"product_id": 1, "qty": 1})
    async with shop.client("orders") as orders:
        response = await orders.get("/metrics")

    assert response.status_code == 200
    for family in REQUIRED_FAMILIES:
        assert family in response.text, family


@pytest.mark.unit
async def test_client_metric_records_each_downstream_target() -> None:
    shop = build_shop()
    async with shop.client("gateway") as gateway:
        await gateway.post("/api/checkout", json={"product_id": 1, "qty": 1})
        await gateway.get("/api/products")
        gateway_metrics = (await gateway.get("/metrics")).text
    async with shop.client("orders") as orders:
        orders_metrics = (await orders.get("/metrics")).text

    assert (
        metric_value(gateway_metrics, "http_client_requests_total", target="orders", status="200")
        == 1
    )
    assert (
        metric_value(
            gateway_metrics, "http_client_requests_total", target="inventory", status="200"
        )
        == 1
    )
    assert (
        metric_value(orders_metrics, "http_client_requests_total", target="payments", status="200")
        == 1
    )
    assert (
        metric_value(orders_metrics, "http_client_requests_total", target="inventory", status="200")
        == 1
    )


@pytest.mark.unit
async def test_request_metrics_use_the_route_template_not_the_raw_path() -> None:
    shop = build_shop()
    async with shop.client("gateway") as gateway:
        await gateway.post("/admin/circuit/orders", json={"state": "close"})
        metrics = (await gateway.get("/metrics")).text

    assert 'route="/admin/circuit/{target}"' in metrics
    assert 'route="/admin/circuit/orders"' not in metrics


@pytest.mark.unit
async def test_build_info_carries_version_and_bug_mode() -> None:
    shop = build_shop(overrides={"payments": {"bug_mode": "slow_query_and_500s", "version": "v2"}})

    async with shop.client("payments") as payments:
        metrics = (await payments.get("/metrics")).text

    assert (
        metric_value(metrics, "shoplite_build_info", version="v2", bug_mode="slow_query_and_500s")
        == 1
    )
