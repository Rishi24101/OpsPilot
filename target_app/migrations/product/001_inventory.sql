CREATE TABLE products (
    sku text PRIMARY KEY CHECK (sku ~ '^[a-z0-9-]{1,40}$'),
    name text NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 100),
    price_cents integer NOT NULL CHECK (price_cents BETWEEN 1 AND 10000000),
    available integer NOT NULL CHECK (available BETWEEN 0 AND 1000000000),
    reserved integer NOT NULL DEFAULT 0 CHECK (reserved >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (available + reserved <= 1000000000)
);

CREATE TABLE reservations (
    order_id uuid PRIMARY KEY,
    state text NOT NULL CHECK (state IN ('RESERVED', 'COMMITTED', 'RELEASED', 'UNAVAILABLE')),
    request_items jsonb NOT NULL CHECK (jsonb_typeof(request_items) = 'array'),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE reservation_items (
    order_id uuid NOT NULL REFERENCES reservations(order_id),
    sku text NOT NULL REFERENCES products(sku),
    quantity integer NOT NULL CHECK (quantity BETWEEN 1 AND 100),
    unit_price_cents integer NOT NULL CHECK (unit_price_cents > 0),
    PRIMARY KEY (order_id, sku)
);
