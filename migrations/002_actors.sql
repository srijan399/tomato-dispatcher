-- migrate:up
CREATE TABLE actors (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    role text NOT NULL CHECK (role IN ('customer', 'restaurant', 'rider', 'admin')),
    capacity integer CHECK (capacity > 0),
    lat double precision CHECK (lat BETWEEN -90 AND 90),
    lng double precision CHECK (lng BETWEEN -180 AND 180),
    pickup geography(Point, 4326) GENERATED ALWAYS AS (
        ST_SetSRID(ST_MakePoint(lng, lat), 4326)::geography
    ) STORED,
    created_at timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT rider_capacity CHECK ((role = 'rider') = (capacity IS NOT NULL)),
    CONSTRAINT restaurant_pickup CHECK (
        (role = 'restaurant' AND lat IS NOT NULL AND lng IS NOT NULL)
        OR (role <> 'restaurant' AND lat IS NULL AND lng IS NULL)
    )
);

-- migrate:down
DROP TABLE actors;
