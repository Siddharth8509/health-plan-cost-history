# The HR application's database, with logical decoding output as JSON for change capture.
# The version matters: only 16.16 and later know the setting output_plugin_libraries, which compose uses.
FROM postgres:16.16-bookworm
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-16-wal2json \
 && rm -rf /var/lib/apt/lists/*
COPY src/sources/hr/ddl/schema.sql /docker-entrypoint-initdb.d/10-schema.sql
COPY docker/source-db/20-capture-role.sh /docker-entrypoint-initdb.d/20-capture-role.sh
