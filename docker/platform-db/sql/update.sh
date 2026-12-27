#!/bin/bash
# Brings the database "ops" up to date. Runs when it is created and at every ".\run.cmd up".
# A new table or column goes into a file of its own in changes/, never into ops.sql: an existing database reads that only once.
# Every file runs once, in the order of the names. It counts only if all of it worked, otherwise nothing of it stays.
set -euo pipefail
cd "$(dirname "$0")"
run() { psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d ops -c 'SET ROLE ops' -c 'SET search_path TO ops' "$@"; }

run -c 'SET client_min_messages TO warning' \
    -c 'CREATE TABLE IF NOT EXISTS schema_change (name text PRIMARY KEY, done_at timestamptz NOT NULL DEFAULT now())'
for file in changes/*.sql; do
    name=$(basename "$file" .sql)
    [ -n "$(run -Atc "SELECT 1 FROM schema_change WHERE name = '$name'")" ] && continue
    run --single-transaction -f "$file" -c "INSERT INTO schema_change (name) VALUES ('$name')"
    echo "Database ops updated: $name"
done
run -f dashboards.sql  # the names people read. Safe to repeat
