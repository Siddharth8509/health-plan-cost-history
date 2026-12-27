#!/bin/bash
# The capture service gets its own login: it can replicate and read, nothing else.
set -euo pipefail
psql -v ON_ERROR_STOP=1 -v pw="$CAPTURE_DB_PASSWORD" -v pub="$PUBLISHER_DB_PASSWORD" -v mon="$READER_DB_PASSWORD" \
     --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
CREATE ROLE capture WITH LOGIN REPLICATION PASSWORD :'pw';
GRANT USAGE ON SCHEMA app TO capture;
GRANT SELECT ON ALL TABLES IN SCHEMA app TO capture;
ALTER DEFAULT PRIVILEGES IN SCHEMA app GRANT SELECT ON TABLES TO capture;

-- The publishing job may only write what the application reads back.
CREATE ROLE publisher WITH LOGIN PASSWORD :'pub';
GRANT USAGE ON SCHEMA serving TO publisher;
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA serving TO publisher;

-- Monitoring sees statistics and replication slots, but no table.
CREATE ROLE monitor WITH LOGIN PASSWORD :'mon';
GRANT pg_monitor TO monitor;
SQL
