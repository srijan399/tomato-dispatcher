-- migrate:up
CREATE TABLE order_creation_keys (
    customer_id uuid NOT NULL REFERENCES actors (id),
    idempotency_key text NOT NULL CHECK (length(idempotency_key) BETWEEN 1 AND 255),
    request_hash bytea NOT NULL CHECK (octet_length(request_hash) = 32),
    order_id uuid UNIQUE REFERENCES orders (id) ON DELETE CASCADE,
    response jsonb,
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (customer_id, idempotency_key),
    -- The key is claimed and completed within one transaction.
    CHECK ((order_id IS NULL) = (response IS NULL))
);

-- migrate:down
DROP TABLE order_creation_keys;
