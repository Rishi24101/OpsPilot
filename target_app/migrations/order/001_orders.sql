CREATE TABLE orders (
    id uuid PRIMARY KEY,
    customer_id uuid NOT NULL,
    items jsonb NOT NULL CHECK (jsonb_typeof(items) = 'array'),
    state text NOT NULL CHECK (state IN (
        'VALIDATING', 'RESERVING', 'PAYING', 'FINALIZING', 'RELEASING', 'CONFIRMED', 'REJECTED'
    )),
    payment_method text NOT NULL CHECK (payment_method IN ('demo-approved', 'demo-declined')),
    total_cents bigint CHECK (total_cents > 0),
    priced_items jsonb CHECK (jsonb_typeof(priced_items) = 'array'),
    error_code text,
    request_id text NOT NULL,
    traceparent text NOT NULL,
    tracestate text,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    deadline_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (state NOT IN ('PAYING', 'FINALIZING', 'CONFIRMED')
           OR (total_cents IS NOT NULL AND priced_items IS NOT NULL))
);

CREATE INDEX orders_customer_created ON orders (customer_id, created_at DESC);
CREATE INDEX orders_recovery_due ON orders (next_attempt_at)
    WHERE state NOT IN ('CONFIRMED', 'REJECTED');
