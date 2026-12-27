"""Weekly care for every lakehouse table: merge small files, forget old versions, remove lost files.

Each load adds files and a new table version. Without this, queries get slower and storage only grows.
Old versions stay readable for two weeks (`SELECT ... FOR TIMESTAMP AS OF`), which is long enough to look into
a problem. The history itself is in the silver tables and is never touched.
"""

from __future__ import annotations

import argparse
import logging
from datetime import datetime, timedelta, timezone

from pyspark.sql import SparkSession

from src.utils import settings
from src.utils import spark as spark_utils
from src.utils.postgres import connection
from src.utils.refusal import start
from src.utils.run_log import job_run
from src.utils.spark import CATALOG

log = logging.getLogger(__name__)
# dbt builds and tests in reports_build, keeps the plans as they were in reports_history, and publishes in reports.
SCHEMAS = ("bronze", "silver", "gold", "reports", "reports_build", "reports_history")
FILE_SIZE = 128 * 1024 * 1024
# How long the run log keeps its details. Alerts and dashboards never look further back. The list of loaded files
# is not here: the files stay in storage, and one that is not on the list would be loaded again.
LOG_DAYS = {
    "job_run": ("started_at", 180), "data_check": ("checked_at", 180), "dbt_result": ("run_at", 90),
    "capture_batch": ("written_at", 90), "rejected_rows": ("recorded_at", 365),
}  # fmt: skip


def tables_in(spark: SparkSession, schemas: tuple[str, ...] = SCHEMAS) -> list[str]:
    found = []
    existing = {r[0] for r in spark.sql(f"SHOW NAMESPACES IN {CATALOG}").collect()}
    for schema in schemas:
        if schema in existing:
            # Views have no files of their own.
            views = {r["viewName"] for r in spark.sql(f"SHOW VIEWS IN {CATALOG}.{schema}").collect()}
            names = {r["tableName"] for r in spark.sql(f"SHOW TABLES IN {CATALOG}.{schema}").collect()}
            found += [f"{schema}.{name}" for name in sorted(names - views)]
    return found


def timestamp(moment: datetime) -> str:
    return f"TIMESTAMP '{moment.astimezone(timezone.utc):%Y-%m-%d %H:%M:%S}'"


def care_for(
    spark: SparkSession, table: str, keep_versions_since: datetime, orphans_before: datetime
) -> dict[str, int]:
    """Returns how many files were merged and removed. The rows in the table stay exactly the same."""
    call = f"CALL {CATALOG}.system"
    # Files are worth merging when there are five or more small ones, or when rows were deleted from them.
    merged = spark.sql(
        f"""{call}.rewrite_data_files(table => '{table}', options => map(
              'target-file-size-bytes', '{FILE_SIZE}', 'min-input-files', '5', 'delete-file-threshold', '1',
              'partial-progress.enabled', 'false'))"""
    ).collect()[0]
    spark.sql(f"{call}.rewrite_manifests(table => '{table}', use_caching => false)")
    expired = spark.sql(
        f"""{call}.expire_snapshots(table => '{table}', older_than => {timestamp(keep_versions_since)},
              retain_last => 5, stream_results => true)"""
    ).collect()[0]
    # Files no version knows about, left by a job that was killed. Younger ones may belong to a job that still runs.
    orphans = spark.sql(
        f"""{call}.remove_orphan_files(table => '{table}', older_than => {timestamp(orphans_before)},
              prefix_listing => true)"""
    ).collect()
    return {
        "merged": merged["rewritten_data_files_count"],
        "into": merged["added_data_files_count"],
        "expired": sum(v for name, v in expired.asDict().items() if name.startswith("deleted_")),
        "orphans": len(orphans),
    }


def trim_run_log() -> int:
    removed = 0
    with connection(settings.ops_db()) as conn, conn.cursor() as cur:
        for table, (column, days) in LOG_DAYS.items():
            cur.execute(
                f"DELETE FROM ops.{table} WHERE {column} < now() - make_interval(days => %s)", (days,)
            )
            removed += cur.rowcount
    return removed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keep-days", type=int, default=14, help="how long old table versions stay readable")
    parser.add_argument("--table", help="only this table, for example silver.employee")
    arguments = parser.parse_args()
    spark = spark_utils.session("iceberg_maintenance")
    now = datetime.now(timezone.utc)

    def one(table: str) -> int:
        with job_run("maintenance", "maintenance", table, "job_iceberg_maintenance") as counts:
            done = care_for(spark, table, now - timedelta(days=arguments.keep_days), now - timedelta(days=3))
            counts.message = (
                f"{done['merged']} files merged into {done['into']}, "
                f"{done['expired']} old files and {done['orphans']} lost files removed"
            )
            return done["merged"] + done["expired"] + done["orphans"]

    changed = spark_utils.for_each_table([arguments.table] if arguments.table else tables_in(spark), one)
    if not arguments.table:
        with job_run("maintenance", "maintenance", "run_log", "job_iceberg_maintenance") as counts:
            counts.deleted = trim_run_log()
    spark.stop()
    spark_utils.report(changed)


if __name__ == "__main__":
    start(main)
