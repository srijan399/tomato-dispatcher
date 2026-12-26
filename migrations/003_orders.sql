-- migrate:up
CREATE TYPE order_status AS ENUM (
    'PLACED', 'ACCEPTED', 'READY', 'PICKED_UP', 'DELIVERED', 'CANCELLED'
);

-- A UUID alone cannot distinguish a restaurant from a rider.
ALTER TABLE actors ADD CONSTRAINT actors_id_role_key UNIQUE (id, role);

CREATE TABLE orders (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id uuid NOT NULL,
    restaurant_id uuid NOT NULL,
    customer_role text GENERATED ALWAYS AS ('customer') STORED,
    restaurant_role text GENERATED ALWAYS AS ('restaurant') STORED,
    total bigint NOT NULL CHECK (total > 0),
    status order_status NOT NULL DEFAULT 'PLACED',
    pickup geography(Point, 4326) NOT NULL,
    dropoff_lat double precision NOT NULL CHECK (dropoff_lat BETWEEN -90 AND 90),
    dropoff_lng double precision NOT NULL CHECK (dropoff_lng BETWEEN -180 AND 180),
    dropoff geography(Point, 4326) GENERATED ALWAYS AS (
        ST_SetSRID(ST_MakePoint(dropoff_lng, dropoff_lat), 4326)::geography
    ) STORED,
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    FOREIGN KEY (customer_id, customer_role) REFERENCES actors (id, role),
    FOREIGN KEY (restaurant_id, restaurant_role) REFERENCES actors (id, role)
);

COMMENT ON COLUMN orders.total IS 'Positive integer in minor currency units';

CREATE INDEX orders_customer_idx ON orders (customer_id, created_at DESC);
CREATE INDEX orders_restaurant_idx ON orders (restaurant_id, created_at DESC);

CREATE TABLE order_status_history (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id uuid NOT NULL REFERENCES orders (id),
    status order_status NOT NULL,
    actor_id uuid NOT NULL REFERENCES actors (id),
    changed_at timestamptz NOT NULL DEFAULT statement_timestamp()
);

CREATE INDEX order_history_idx ON order_status_history (order_id, changed_at, id);
CREATE UNIQUE INDEX order_placed_once ON order_status_history (order_id)
    WHERE status = 'PLACED';

CREATE FUNCTION prepare_order() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status <> 'PLACED' THEN
        RAISE EXCEPTION 'Orders must start in PLACED' USING ERRCODE = '23514';
    END IF;

    SELECT pickup INTO NEW.pickup FROM actors
    WHERE id = NEW.restaurant_id AND role = 'restaurant';
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Unknown restaurant' USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER prepare_order BEFORE INSERT ON orders
    FOR EACH ROW EXECUTE FUNCTION prepare_order();

-- An order and its initial history entry always succeed or fail together.
CREATE FUNCTION record_placement() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO order_status_history (order_id, status, actor_id, changed_at)
    VALUES (NEW.id, NEW.status, NEW.customer_id, NEW.created_at);
    RETURN NEW;
END;
$$;

CREATE TRIGGER record_placement AFTER INSERT ON orders
    FOR EACH ROW EXECUTE FUNCTION record_placement();

-- migrate:down
DROP TABLE order_status_history;
DROP TABLE orders;
DROP FUNCTION record_placement();
DROP FUNCTION prepare_order();
ALTER TABLE actors DROP CONSTRAINT actors_id_role_key;
DROP TYPE order_status;
