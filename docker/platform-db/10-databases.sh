#!/bin/bash
# One database and one login per platform service, so none can touch another's data.
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
     -v airflow_pw="$AIRFLOW_DB_PASSWORD" -v catalog_pw="$CATALOG_DB_PASSWORD" \
     -v ops_pw="$OPS_DB_PASSWORD" -v reader_pw="$READER_DB_PASSWORD" <<'SQL'
CREATE ROLE airflow WITH LOGIN PASSWORD :'airflow_pw';
CREATE ROLE catalog WITH LOGIN PASSWORD :'catalog_pw';
CREATE ROLE ops     WITH LOGIN PASSWORD :'ops_pw';
CREATE ROLE reader  WITH LOGIN PASSWORD :'reader_pw';
CREATE DATABASE airflow         OWNER airflow;
CREATE DATABASE iceberg_catalog OWNER catalog;
CREATE DATABASE ops             OWNER ops;
GRANT pg_monitor TO reader;
SQL
PGPASSWORD="$OPS_DB_PASSWORD" psql -v ON_ERROR_STOP=1 --username ops --dbname ops \
    -f /docker-entrypoint-initdb.d/sql/ops.sql
bash /docker-entrypoint-initdb.d/sql/update.sh
