#!/bin/sh
set -eu
psql --username postgres --dbname "$POSTGRES_DB" --set ON_ERROR_STOP=1 <<'SQL'
\getenv app WAVY_DB_ROLE
\getenv password WAVY_DB_PASSWORD
\getenv db POSTGRES_DB
CREATE ROLE :"app" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'password';
ALTER DATABASE :"db" OWNER TO :"app";
SQL
