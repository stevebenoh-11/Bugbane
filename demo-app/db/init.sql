-- ShopLite schema. Runs once, when the shop-db volume is first created.

CREATE TABLE products (
    id          INT PRIMARY KEY,
    name        TEXT NOT NULL,
    price_cents INT NOT NULL CHECK (price_cents >= 0),
    stock       BIGINT NOT NULL CHECK (stock >= 0)
);

-- Stock is effectively unlimited so steady load never runs out during a demo or an eval run.
INSERT INTO products (id, name, price_cents, stock)
SELECT g, 'Product ' || g, 500 + g * 100, 1000000000
FROM generate_series(1, 10) AS g;

CREATE TABLE orders (
    id           UUID PRIMARY KEY,
    product_id   INT NOT NULL REFERENCES products (id),
    qty          INT NOT NULL CHECK (qty > 0),
    amount_cents INT NOT NULL CHECK (amount_cents >= 0),
    status       TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE payments (
    id           UUID PRIMARY KEY,
    order_id     UUID NOT NULL,
    amount_cents INT NOT NULL CHECK (amount_cents >= 0),
    status       TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX payments_order_id_idx ON payments (order_id);
