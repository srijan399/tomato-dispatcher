-- The image installs PostGIS first. Application migrations run as tomato.
\getenv app_password TOMATO_DB_PASSWORD
CREATE ROLE tomato LOGIN PASSWORD :'app_password';
GRANT USAGE, CREATE ON SCHEMA public TO tomato;
