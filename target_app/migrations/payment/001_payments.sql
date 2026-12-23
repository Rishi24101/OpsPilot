CREATE TABLE payments (
    order_id uuid PRIMARY KEY,
    amount_cents bigint NOT NULL CHECK (amount_cents > 0),
    status text NOT NULL CHECK (status IN ('SUCCEEDED', 'DECLINED', 'CANCELLED')),
    payment_method text CHECK (payment_method IN ('demo-approved', 'demo-declined')),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((status = 'CANCELLED') = (payment_method IS NULL))
);
