"""Test doubles and a harness that wires all four services in-process (no Docker, no network).

Shipped in the package so every test suite (service, eval) can reuse it; never used at runtime.
"""

import dataclasses
import random
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final
from uuid import UUID

import httpx
from fastapi import FastAPI
from prometheus_client.parser import text_string_to_metric_families

from shoplite.app import create_app
from shoplite.settings import ROLES, Role, Settings
from shoplite.store import Product, StoreUnavailable

CHAOS_TOKEN: Final = "chaos-token"  # noqa: S105 - fixed value for in-process tests only
ADMIN_TOKEN: Final = "admin-token"  # noqa: S105 - fixed value for in-process tests only
INITIAL_STOCK: Final = 1000
SEEDED_PRODUCTS: Final = 10


def _seed_products() -> dict[int, Product]:
    return {
        i: Product(id=i, name=f"Product {i}", price_cents=500 + i * 100, stock=INITIAL_STOCK)
        for i in range(1, SEEDED_PRODUCTS + 1)
    }


@dataclass(frozen=True)
class OrderRow:
    id: UUID
    product_id: int
    qty: int
    amount_cents: int
    status: str


@dataclass(frozen=True)
class PaymentRow:
    id: UUID
    order_id: UUID
    amount_cents: int


@dataclass
class InMemoryDatabase:
    """Shared by the three DB roles, like shop-db; each role still has its own 'pool'."""

    products: dict[int, Product] = field(default_factory=_seed_products)
    orders: dict[UUID, OrderRow] = field(default_factory=dict)
    payments: dict[UUID, PaymentRow] = field(default_factory=dict)


class InMemoryStore:
    def __init__(self, db: InMemoryDatabase, pool_size: int = 5) -> None:
        self.db = db
        self.slow_queries = 0
        self._size = pool_size
        self._held = False

    def _check(self) -> None:
        if self._held:
            raise StoreUnavailable("timed out acquiring a connection from the pool")

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def list_products(self) -> list[Product]:
        self._check()
        return [self.db.products[key] for key in sorted(self.db.products)]

    async def get_price_cents(self, product_id: int) -> int | None:
        self._check()
        product = self.db.products.get(product_id)
        return None if product is None else product.price_cents

    async def reserve(self, product_id: int, qty: int) -> int | None:
        self._check()
        product = self.db.products.get(product_id)
        if product is None or product.stock < qty:
            return None
        self.db.products[product_id] = dataclasses.replace(product, stock=product.stock - qty)
        return product.stock - qty

    async def create_order(
        self, order_id: UUID, product_id: int, qty: int, amount_cents: int
    ) -> None:
        self._check()
        self.db.orders[order_id] = OrderRow(order_id, product_id, qty, amount_cents, "pending")

    async def set_order_status(self, order_id: UUID, status: str) -> None:
        self._check()
        self.db.orders[order_id] = dataclasses.replace(self.db.orders[order_id], status=status)

    async def create_payment(self, payment_id: UUID, order_id: UUID, amount_cents: int) -> None:
        self._check()
        self.db.payments[payment_id] = PaymentRow(payment_id, order_id, amount_cents)

    async def slow_query(self, seconds: float) -> None:
        self._check()
        self.slow_queries += 1  # counted, not slept: keeps the suite fast

    def pool_in_use(self) -> int:
        return self._size if self._held else 0

    def pool_size(self) -> int:
        return self._size

    async def hold_all_connections(self) -> None:
        self._held = True

    async def release_held(self) -> None:
        self._held = False


class InMemoryPriceCache:
    def __init__(self) -> None:
        self.prices: dict[int, int] = {}

    async def get_price(self, product_id: int) -> int | None:
        return self.prices.get(product_id)

    async def set_price(self, product_id: int, price_cents: int) -> None:
        self.prices[product_id] = price_cents

    async def close(self) -> None:
        return None


class StaticResolver:
    """Returns the service name itself, so AppRoutingTransport can route by host."""

    async def pick(self, host: str, port: int) -> str:
        return host


class AppRoutingTransport(httpx.AsyncBaseTransport):
    """Send each request to the in-process app named by the URL host."""

    def __init__(self, apps: Mapping[str, FastAPI]) -> None:
        self._apps = apps

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        app = self._apps[request.url.host]
        return await httpx.ASGITransport(app=app).handle_async_request(request)


def make_settings(service: Role, **overrides: Any) -> Settings:
    base = Settings(
        service=service,
        version="v1",
        bug_mode="none",
        chaos_enabled=True,
        chaos_token=CHAOS_TOKEN,
        admin_token=ADMIN_TOKEN,
        db_dsn="memory://" if service != "gateway" else None,
        redis_url="memory://" if service == "orders" else None,
    )
    return dataclasses.replace(base, **overrides)


@dataclass(frozen=True)
class ShopHarness:
    apps: Mapping[str, FastAPI]
    db: InMemoryDatabase
    stores: Mapping[str, InMemoryStore]
    exits: list[int]
    chaos_headers: Mapping[str, str] = field(default_factory=lambda: {"X-Chaos-Token": CHAOS_TOKEN})

    def client(self, service: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.apps[service]), base_url=f"http://{service}"
        )


def build_shop(
    overrides: Mapping[str, Mapping[str, Any]] | None = None, seed: int = 7
) -> ShopHarness:
    db = InMemoryDatabase()
    exits: list[int] = []
    apps: dict[str, FastAPI] = {}
    stores: dict[str, InMemoryStore] = {}
    transport = AppRoutingTransport(apps)  # filled below; looked up at request time
    for role in ROLES:
        settings = make_settings(role, **(overrides or {}).get(role, {}))
        store = InMemoryStore(db) if settings.uses_db else None
        if store is not None:
            stores[role] = store
        apps[role] = create_app(
            settings,
            store=store,
            cache=InMemoryPriceCache() if settings.uses_cache else None,
            transport=transport,
            resolver=StaticResolver(),
            rng=random.Random(seed),
            exit_fn=exits.append,
            leak_tick_s=0.01,
            crash_delay_s=0.0,
        )
    return ShopHarness(apps=apps, db=db, stores=stores, exits=exits)


def metric_value(exposition: str, name: str, **labels: str) -> float:
    """Value of the first sample called `name` whose labels include `labels`."""
    for family in text_string_to_metric_families(exposition):
        for sample in family.samples:
            if sample.name == name and all(sample.labels.get(k) == v for k, v in labels.items()):
                return float(sample.value)
    raise KeyError(f"{name}{labels} not found in exposition")
