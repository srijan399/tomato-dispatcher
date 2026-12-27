-- migrate:up
CREATE TABLE dispatch_jobs (
    order_id uuid PRIMARY KEY REFERENCES orders (id) ON DELETE CASCADE,
    due_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0)
);

CREATE INDEX dispatch_jobs_due_idx ON dispatch_jobs (due_at, order_id);

-- Orders already waiting for dispatch when this migration runs.
INSERT INTO dispatch_jobs (order_id)
SELECT o.id FROM orders o
WHERE o.status = 'READY'
  AND NOT EXISTS (
      SELECT 1 FROM assignments a
      WHERE a.order_id = o.id AND a.released_at IS NULL
  );

-- migrate:down
DROP TABLE dispatch_jobs;
