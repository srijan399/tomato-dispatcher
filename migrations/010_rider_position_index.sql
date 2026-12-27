-- migrate:up
CREATE INDEX rider_locations_position_gist ON rider_locations USING gist (position);

-- migrate:down
DROP INDEX rider_locations_position_gist;
