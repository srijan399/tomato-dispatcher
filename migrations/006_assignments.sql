-- migrate:up
CREATE TABLE assignments (
    order_id uuid PRIMARY KEY REFERENCES orders (id) ON DELETE CASCADE,
    rider_id uuid NOT NULL,
    rider_role text GENERATED ALWAYS AS ('rider') STORED,
    accepted_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    released_at timestamptz,
    FOREIGN KEY (rider_id, rider_role) REFERENCES actors (id, role)
);

-- migrate:down
DROP TABLE assignments;
