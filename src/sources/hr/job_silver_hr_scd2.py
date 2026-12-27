"""bronze.<table> -> silver.<table>: every version of every record, with the time it was true (SCD2).

For each record in the new batch the whole timeline is rebuilt from bronze. That makes the job simple to trust:
running it again gives the same rows, and a change that arrives late lands in its correct place.

python job_silver_hr_scd2.py                      only records with new changes
python job_silver_hr_scd2.py --rebuild employee   build the whole table again from bronze, to repair it
"""

from __future__ import annotations

import argparse
import logging

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.window import Window

from src.sources.hr.tables import NOT_BUSINESS_COLUMNS, PRIMARY_KEYS, TABLES
from src.utils import spark as spark_utils
from src.utils.merge import sync
from src.utils.refusal import start
from src.utils.run_log import get_watermark, job_run, set_watermark

log = logging.getLogger(__name__)
PIPELINE = "hr_history"
END_OF_TIME = "9999-12-31 00:00:00"
BRONZE_ONLY = ("Op", "dms_timestamp", "dms_change_seq", "dms_stream_position", "_source_file", "_batch_id", "_loaded_at", "_airflow_run_id")  # fmt: skip


def row_hash(columns: list[str]) -> Column:
    """One code for the content of a row. Empty columns are left out, so adding a column changes no hash."""
    business = sorted(c for c in columns if c not in NOT_BUSINESS_COLUMNS)
    return F.sha2(
        F.to_json(F.struct(*(F.col(f"`{c}`") for c in business)), {"ignoreNullFields": "true"}), 256
    )


def build_versions(events: DataFrame, keys: list[str]) -> DataFrame:
    """Turn the change events of some records into their versions.

    1. The same change can arrive twice: keep one per change number.
    2. Sort by change number, never by clock.
    3. Drop events that change nothing.
    4. A version lasts until the next one starts. A delete ends the last version and marks it.
    """
    columns = [c for c in events.columns if c not in BRONZE_ONLY]
    in_order = Window.partitionBy(*keys).orderBy("_change_seq")
    until_now = in_order.rowsBetween(Window.unboundedPreceding, Window.currentRow)
    repeats = Window.partitionBy(*keys, "dms_change_seq").orderBy("_batch_id", "_source_file")

    steps = (
        events.withColumn("_repeat", F.row_number().over(repeats))
        .where("_repeat = 1")
        .withColumn("_change_seq", F.col("dms_change_seq"))
        .withColumn("_row_hash", row_hash(columns))
        .withColumn("_deleted", F.col("Op") == "D")
        .withColumn("_state", F.when(F.col("_deleted"), F.lit("deleted")).otherwise(F.col("_row_hash")))
        .withColumn("_before", F.lag("_state").over(in_order))
        # The first event always counts, unless it deletes something we never saw.
        .where(
            F.when(F.col("_before").isNull(), ~F.col("_deleted")).otherwise(
                F.col("_state") != F.col("_before")
            )
        )
        # A clock can jump back; a version never starts before the one it replaces.
        .withColumn("_valid_from", F.max("dms_timestamp").over(until_now))
        .withColumn("_next_from", F.lead("_valid_from").over(in_order))
        .withColumn("_next_deletes", F.lead("_deleted").over(in_order))
        .where(~F.col("_deleted"))
    )
    return steps.select(
        *(F.col(f"`{c}`") for c in columns),
        F.col("_next_from").isNull().alias("_is_active"),
        F.coalesce("_next_deletes", F.lit(False)).alias("_is_deleted"),
        "_valid_from",
        F.coalesce("_next_from", F.lit(END_OF_TIME).cast("timestamp")).alias("_valid_to"),
        "_row_hash",
        "_change_seq",
    )


def update_table(spark: SparkSession, table: str, rebuild: bool = False) -> int:
    with job_run(PIPELINE, "silver", table, "job_silver_hr_scd2") as counts:
        source, target, keys = f"bronze.{table}", f"silver.{table}", list(PRIMARY_KEYS[table])
        done = 0 if rebuild else get_watermark(PIPELINE, "silver", table)
        if not spark_utils.table_exists(spark, source):
            counts.skipped = True
            return 0
        bronze = spark.table(f"lakehouse.{source}")
        fresh = bronze.where(F.col("_batch_id") > done)
        found = fresh.agg(F.count("*").alias("n"), F.max("_batch_id").alias("last")).first()
        assert found is not None
        if found["n"] == 0:
            counts.skipped = True
            return 0
        counts.read = found["n"]
        if rebuild:
            # The number of the last batch stays the same, but the history doesn't. So check it again.
            set_watermark(PIPELINE, "check", table, 0)
        touched = fresh.select(*keys).distinct()
        if rebuild and spark_utils.table_exists(spark, target):
            # Include records that are only in silver, so that they are removed.
            touched = touched.unionByName(spark.table(f"lakehouse.{target}").select(*keys)).distinct()
        touched = touched.cache()
        events = bronze.join(touched, keys, "left_semi") if done else bronze
        now = F.current_timestamp()
        versions = build_versions(events, keys).select(
            "*",
            F.lit(found["last"]).cast("bigint").alias("_batch_id"),
            now.alias("_created_at"),
            now.alias("_updated_at"),
            spark_utils.run_id().alias("_airflow_run_id"),
        )
        compare = ["_row_hash", "_valid_from", "_valid_to", "_is_active", "_is_deleted"]
        if rebuild:
            # Every column is compared, because a damaged row may still carry the right hash.
            compare += [c for c in versions.columns if not c.startswith("_")]
        changes = sync(spark, target, versions, [*keys, "_change_seq"], compare, touched)
        counts.inserted, counts.updated, counts.deleted = changes.inserted, changes.updated, changes.deleted
        set_watermark(PIPELINE, "silver", table, found["last"])
        touched.unpersist()
        return changes.total


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--rebuild", choices=TABLES, help="build this one table again from bronze")
    args = parser.parse_args()
    spark = spark_utils.session("silver_hr_scd2")
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lakehouse.silver")
    tables = [args.rebuild] if args.rebuild else TABLES
    changed = spark_utils.for_each_table(tables, lambda t: update_table(spark, t, bool(args.rebuild)))
    spark.stop()
    spark_utils.report(changed)


if __name__ == "__main__":
    start(main)
