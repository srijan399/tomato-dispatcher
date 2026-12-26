-- migrate:up
-- Local images provision this extension before the application role connects.
CREATE EXTENSION IF NOT EXISTS postgis;
SELECT postgis_lib_version();

-- migrate:down
-- PostGIS is shared infrastructure. Leave existing spatial data intact.
SELECT 1;
