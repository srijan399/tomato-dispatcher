-- migrate:up
CREATE TABLE rider_locations (
    rider_id uuid PRIMARY KEY,
    rider_role text GENERATED ALWAYS AS ('rider') STORED,
    lat double precision NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lng double precision NOT NULL CHECK (lng BETWEEN -180 AND 180),
    position geography(Point, 4326) GENERATED ALWAYS AS (
        ST_SetSRID(ST_MakePoint(lng, lat), 4326)::geography
    ) STORED,
    received_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    FOREIGN KEY (rider_id, rider_role) REFERENCES actors (id, role) ON DELETE CASCADE
);

-- migrate:down
DROP TABLE rider_locations;
