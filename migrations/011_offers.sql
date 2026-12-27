-- migrate:up
CREATE TABLE offers (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    order_id uuid NOT NULL REFERENCES orders (id) ON DELETE CASCADE,
    rider_id uuid NOT NULL,
    rider_role text GENERATED ALWAYS AS ('rider') STORED,
    status text NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'ACCEPTED', 'EXPIRED', 'CANCELLED')),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    expires_at timestamptz NOT NULL DEFAULT statement_timestamp() + interval '30 seconds',
    CHECK (expires_at > created_at),
    FOREIGN KEY (rider_id, rider_role) REFERENCES actors (id, role)
);

CREATE UNIQUE INDEX offers_one_pending_per_order ON offers (order_id)
    WHERE status = 'PENDING';
CREATE INDEX offers_pending_by_rider ON offers (rider_id, expires_at)
    WHERE status = 'PENDING';
CREATE INDEX assignments_active_by_rider ON assignments (rider_id)
    WHERE released_at IS NULL;

-- migrate:down
DROP INDEX assignments_active_by_rider;
DROP TABLE offers;
