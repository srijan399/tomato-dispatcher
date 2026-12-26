\set ON_ERROR_STOP on
SELECT current_database(), current_user, current_setting('server_version'),
       postgis_lib_version();

BEGIN;
CREATE TABLE public.tomato_smoke_check (
    point geography(Point, 4326) NOT NULL
);
INSERT INTO public.tomato_smoke_check VALUES ('SRID=4326;POINT(0 0)');

-- One degree of longitude on the equator is about 111.32 km.
SELECT round(ST_Distance(point, 'SRID=4326;POINT(1 0)'::geography)) AS metres,
       current_database() = :'expected_db'
         AND current_user = 'tomato'
         AND NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)
         AND ST_DWithin(point, 'SRID=4326;POINT(1 0)'::geography, 112000)
         AND NOT ST_DWithin(point, 'SRID=4326;POINT(1 0)'::geography, 111000)
         AS passed
FROM public.tomato_smoke_check
\gset
ROLLBACK;
\echo Distance in metres: :metres
\if :passed
    \echo Database check passed
\else
    DO $$ BEGIN RAISE EXCEPTION 'Unexpected database, role or distance'; END $$;
\endif
