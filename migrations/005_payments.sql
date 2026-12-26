-- migrate:up
CREATE TABLE payments (
    event_id text PRIMARY KEY,
    order_id uuid NOT NULL UNIQUE REFERENCES orders (id),
    amount bigint NOT NULL CHECK (amount > 0),
    paid_at timestamptz NOT NULL DEFAULT statement_timestamp()
);

-- migrate:down
DROP TABLE payments;
