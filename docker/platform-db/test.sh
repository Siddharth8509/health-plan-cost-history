#!/bin/bash
# Tests sql/update.sh on a real Postgres that exists only for this:  .\run.cmd test database
set -uo pipefail
work=$(mktemp -d)
cp -r /platform-db/. "$work"
export POSTGRES_USER=platform_admin AIRFLOW_DB_PASSWORD=a CATALOG_DB_PASSWORD=b OPS_DB_PASSWORD=c READER_DB_PASSWORD=d
export PGDATA="$work/data" PGHOST="$work"
{ initdb -U "$POSTGRES_USER" --auth=trust && pg_ctl start -w -o "-k $work -c listen_addresses= -c fsync=off"; } >"$work/log" 2>&1 || { cat "$work/log"; exit 1; }
failed=0
ask() { psql -U "$POSTGRES_USER" -d ops -Atc "$1" 2>&1; }
check() {  # what, wanted, found
    if [ "$2" = "$3" ]; then echo "  ok      $1"; else echo "  FAILED  $1"; echo "          wanted: $2"; echo "          found:  $3"; failed=1; fi
}
files=$(cd "$work/sql/changes" && ls ./*.sql | wc -l)

# The first start of a new platform. The path is where Postgres finds these files there.
sed "s#/docker-entrypoint-initdb.d#$work#g" "$work/10-databases.sh" >"$work/first.sh"
bash "$work/first.sh" >"$work/log" 2>&1 || cat "$work/log"
check 'a new database has all changes' "$files" "$(ask 'SELECT count(*) FROM ops.schema_change')"

# A platform from before there were changes: only ops.sql has run, and there is data in it
ask 'DROP TABLE ops.schema_change; DROP INDEX ops.job_run_airflow_run' >/dev/null
ask "INSERT INTO ops.watermark (pipeline, layer, table_name, value) VALUES ('p', 'l', 't', 7)" >/dev/null
bash "$work/sql/update.sh" >/dev/null 2>&1
check 'an old database gets them too' "$files, 1" "$(ask 'SELECT count(*) FROM ops.schema_change'), $(ask "SELECT count(*) FROM pg_indexes WHERE indexname = 'job_run_airflow_run'")"
check 'its data is still there' 7 "$(ask 'SELECT value FROM ops.watermark')"

cat >"$work/sql/changes/9001_test.sql" <<'E2'
ALTER TABLE watermark ADD COLUMN note text;
CREATE TABLE extra (id int);
E2
bash "$work/sql/update.sh" >/dev/null 2>&1
check 'a new column and table arrive, in schema ops, and jobs own them' 'ops' "$(ask "SELECT tableowner FROM pg_tables WHERE schemaname = 'ops' AND tablename = 'extra'")"
check 'Grafana and Trino can read a new table' t "$(ask "SELECT has_table_privilege('reader', 'ops.extra', 'SELECT')")"
bash "$work/sql/update.sh" >"$work/log" 2>&1
check 'every change runs once' '0, ' "$?, $(grep -i 'updated' "$work/log")"

# The second statement is wrong. 9010 has to come after 9002, and must not run at all.
printf 'CREATE TABLE half (id int);\nALTER TABLE nothing ADD COLUMN x int;\n' >"$work/sql/changes/9002_wrong.sql"
echo 'CREATE TABLE later (id int);' >"$work/sql/changes/9010_later.sql"
bash "$work/sql/update.sh" >/dev/null 2>&1
check 'a wrong change stops the update' 1 "$(($? != 0))"
check 'nothing of it stays, and nothing after it has run' '0' "$(ask "SELECT count(*) FROM pg_tables WHERE tablename IN ('half', 'later')")"
echo 'CREATE TABLE half (id int);' >"$work/sql/changes/9002_wrong.sql"
bash "$work/sql/update.sh" >/dev/null 2>&1
check 'once repaired, it goes on from there' '2' "$(ask "SELECT count(*) FROM pg_tables WHERE tablename IN ('half', 'later')")"

pg_ctl stop -m immediate >/dev/null 2>&1
rm -rf "$work"
[ $failed = 0 ] && echo 'All good.'
exit $failed
