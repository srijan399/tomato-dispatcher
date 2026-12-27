-- migrate:up
CREATE VIEW riders_with_capacity AS
SELECT a.id AS rider_id
FROM actors a
WHERE a.role = 'rider' AND a.capacity >
    (SELECT count(*) FROM assignments
     WHERE rider_id = a.id AND released_at IS NULL)
  + (SELECT count(*) FROM offers
     WHERE rider_id = a.id AND status = 'PENDING'
       AND expires_at > statement_timestamp());

-- migrate:down
DROP VIEW riders_with_capacity;
