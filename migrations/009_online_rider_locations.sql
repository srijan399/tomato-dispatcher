-- migrate:up
CREATE VIEW online_rider_locations AS
SELECT rider_id, position, received_at
FROM rider_locations
WHERE received_at > statement_timestamp() - INTERVAL '60 seconds';

-- migrate:down
DROP VIEW online_rider_locations;
