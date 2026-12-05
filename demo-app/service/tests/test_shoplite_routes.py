import dataclasses

import pytest

from shoplite.testing import ADMIN_TOKEN, build_shop


@pytest.mark.unit
async def test_checkout_through_gateway_creates_a_paid_order() -> None:
    shop = build_shop()

    async with shop.client("gateway") as client:
        response = await client.post("/api/checkout", json={"product_id": 2, "qty": 3})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "paid"
    assert body["degraded"] is False
    assert body["amount_cents"] == 3 * shop.db.products[2].price_cents
    assert len(shop.db.payments) == 1
    assert shop.db.products[2].stock == 997


@pytest.mark.unit
async def test_checkout_accepts_get_without_body() -> None:
    shop = build_shop()

    async with shop.client("gateway") as client:
        response = await client.get("/api/checkout")

    assert response.status_code == 200
    assert response.json()["status"] == "paid"


@pytest.mark.unit
async def test_products_are_listed_through_the_gateway() -> None:
    shop = build_shop()

    async with shop.client("gateway") as client:
        response = await client.get("/api/products")

    assert response.status_code == 200
    assert len(response.json()["items"]) == 10


@pytest.mark.unit
async def test_out_of_stock_returns_409_end_to_end() -> None:
    shop = build_shop()
    shop.db.products[5] = dataclasses.replace(shop.db.products[5], stock=0)

    async with shop.client("gateway") as client:
        response = await client.post("/api/checkout", json={"product_id": 5, "qty": 1})

    assert response.status_code == 409
    assert shop.db.orders == {}


@pytest.mark.unit
async def test_open_inventory_circuit_in_orders_defers_reservation_but_still_sells() -> None:
    shop = build_shop()
    async with shop.client("orders") as orders:
        opened = await orders.post(
            "/admin/circuit/inventory",
            json={"state": "open"},
            headers={"X-Admin-Token": ADMIN_TOKEN},
        )
    assert opened.status_code == 200

    async with shop.client("gateway") as client:
        response = await client.post("/api/checkout", json={"product_id": 1, "qty": 1})

    assert response.status_code == 200
    assert response.json()["degraded"] is True
    assert shop.db.products[1].stock == 1000


@pytest.mark.unit
async def test_open_orders_circuit_in_gateway_returns_degraded_acceptance() -> None:
    shop = build_shop()
    async with shop.client("gateway") as client:
        await client.post(
            "/admin/circuit/orders", json={"state": "open"}, headers={"X-Admin-Token": ADMIN_TOKEN}
        )
        response = await client.post("/api/checkout", json={"product_id": 1, "qty": 1})

    assert response.status_code == 200
    assert response.json() == {
        "order_id": None,
        "status": "accepted_offline",
        "amount_cents": None,
        "degraded": True,
    }


@pytest.mark.unit
async def test_open_inventory_circuit_in_gateway_returns_empty_degraded_catalog() -> None:
    shop = build_shop()
    async with shop.client("gateway") as client:
        await client.post(
            "/admin/circuit/inventory",
            json={"state": "open"},
            headers={"X-Admin-Token": ADMIN_TOKEN},
        )
        response = await client.get("/api/products")

    assert response.status_code == 200
    assert response.json() == {"items": [], "degraded": True}


@pytest.mark.unit
@pytest.mark.parametrize("headers", [{}, {"X-Admin-Token": "wrong"}])
async def test_circuit_admin_requires_the_admin_token(headers: dict[str, str]) -> None:
    shop = build_shop()

    async with shop.client("gateway") as client:
        response = await client.post(
            "/admin/circuit/orders", json={"state": "open"}, headers=headers
        )

    assert response.status_code == 401


@pytest.mark.unit
async def test_circuit_admin_rejects_unknown_target() -> None:
    shop = build_shop()

    async with shop.client("gateway") as client:
        response = await client.post(
            "/admin/circuit/payments",
            json={"state": "open"},
            headers={"X-Admin-Token": ADMIN_TOKEN},
        )

    assert response.status_code == 404


@pytest.mark.unit
async def test_payments_failure_propagates_as_502_at_the_gateway() -> None:
    shop = build_shop()
    async with shop.client("payments") as payments:
        await payments.post("/chaos/error-rate?pct=100", headers=shop.chaos_headers)

    async with shop.client("gateway") as client:
        response = await client.post("/api/checkout", json={"product_id": 1, "qty": 1})

    assert response.status_code == 502
    assert next(iter(shop.db.orders.values())).status == "payment_failed"


@pytest.mark.unit
async def test_v2_bug_mode_fails_roughly_30_percent_of_requests() -> None:
    shop = build_shop(overrides={"payments": {"bug_mode": "slow_query_and_500s", "version": "v2"}})

    async with shop.client("payments") as payments:
        statuses = [
            (
                await payments.post(
                    "/payments",
                    json={"order_id": "00000000-0000-0000-0000-000000000001", "amount_cents": 100},
                )
            ).status_code
            for _ in range(200)
        ]

    failure_ratio = statuses.count(500) / len(statuses)
    assert 0.2 <= failure_ratio <= 0.4
    assert shop.stores["payments"].slow_queries == 200
