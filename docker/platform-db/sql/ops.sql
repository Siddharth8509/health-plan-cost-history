-- The run log: what every job did, what it checked, and how far it has read.
-- Jobs write as "ops". Grafana and Trino read as "reader".
-- This is how the database starts. Existing ones never read it again, so whatever is new goes into the folder changes/.
CREATE SCHEMA ops AUTHORIZATION ops;
ALTER ROLE ops SET search_path TO ops;
SET search_path TO ops;

-- One row per job, layer and table.
CREATE TABLE job_run (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    pipeline      text NOT NULL,          -- hr_history, plan_feed, recommendations, reports, quality, maintenance
    layer         text NOT NULL,          -- landing, bronze, silver, gold, serving, check
    table_name    text NOT NULL,
    job_name      text NOT NULL,
    airflow_run_id text,
    status        text NOT NULL CHECK (status IN ('running', 'success', 'skipped', 'failed')),
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    duration_s    double precision GENERATED ALWAYS AS (EXTRACT(EPOCH FROM finished_at - started_at)) STORED,
    rows_read     bigint NOT NULL DEFAULT 0,
    rows_inserted bigint NOT NULL DEFAULT 0,
    rows_updated  bigint NOT NULL DEFAULT 0,
    rows_deleted  bigint NOT NULL DEFAULT 0,
    rows_rejected bigint NOT NULL DEFAULT 0,
    message       text
);
CREATE INDEX ON job_run (pipeline, layer, finished_at DESC);
CREATE INDEX ON job_run (table_name, finished_at DESC);
CREATE INDEX ON job_run (started_at);

-- How far each step has read. One row per pipeline, layer and table.
CREATE TABLE watermark (
    pipeline   text NOT NULL,
    layer      text NOT NULL,
    table_name text NOT NULL,
    value      bigint NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (pipeline, layer, table_name)
);

-- Files already loaded to bronze, so each is loaded once.
CREATE TABLE loaded_file (
    path       text PRIMARY KEY,
    pipeline   text NOT NULL,
    table_name text NOT NULL,
    etag       text,
    size_bytes bigint,
    batch_id   bigint NOT NULL,
    loaded_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON loaded_file (pipeline, table_name);

-- Rows a job refused, with the reason and one example.
CREATE TABLE rejected_rows (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    pipeline    text NOT NULL,
    table_name  text NOT NULL,
    reason      text NOT NULL,
    row_count   bigint NOT NULL,
    example     text
);
CREATE INDEX ON rejected_rows (recorded_at);

-- Results of the data checks.
CREATE TABLE data_check (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    checked_at    timestamptz NOT NULL DEFAULT now(),
    check_name    text NOT NULL,          -- source_vs_gold, known_columns, scd2_valid, plan_counts, delivery_complete, history_vs_app_log
    table_name    text NOT NULL,
    passed        boolean NOT NULL,
    checked_count bigint NOT NULL,
    failed_count  bigint NOT NULL,
    skipped_count bigint NOT NULL DEFAULT 0,
    details       jsonb
);
CREATE INDEX ON data_check (check_name, table_name, checked_at DESC);

-- Change capture: is it alive, and how far behind?
CREATE TABLE capture_status (
    slot_name      text PRIMARY KEY,
    heartbeat_at   timestamptz NOT NULL,
    started_at     timestamptz NOT NULL,
    confirmed_lsn  bigint NOT NULL,
    backlog_bytes  bigint NOT NULL,
    last_event_at  timestamptz,
    events_total   bigint NOT NULL DEFAULT 0
);
CREATE TABLE capture_batch (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    written_at   timestamptz NOT NULL DEFAULT now(),
    table_name   text NOT NULL,
    path         text NOT NULL,
    inserts      integer NOT NULL,
    updates      integer NOT NULL,
    deletes      integer NOT NULL,
    first_commit timestamptz NOT NULL,
    last_commit  timestamptz NOT NULL
);
CREATE INDEX ON capture_batch (written_at);

-- One row per dbt model, test, seed or snapshot in each run.
CREATE TABLE dbt_result (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_at         timestamptz NOT NULL DEFAULT now(),
    invocation_id  text NOT NULL,
    node_id        text NOT NULL,
    resource_type  text NOT NULL,
    name           text NOT NULL,
    status         text NOT NULL,
    execution_s    double precision NOT NULL,
    failures       bigint,
    message        text
);
CREATE INDEX ON dbt_result (run_at);

-- Facts the DAGs need before they start, for example "the history has been loaded".
CREATE TABLE platform_state (
    name       text PRIMARY KEY,
    value      text NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

GRANT USAGE ON SCHEMA ops TO reader;
GRANT SELECT ON ALL TABLES IN SCHEMA ops TO reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA ops GRANT SELECT ON TABLES TO reader;
