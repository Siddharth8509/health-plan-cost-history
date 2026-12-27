"""silver.<table> -> gold.<table>: the current version of every record that still exists.

python job_gold_hr.py                      only records that changed since the last run
python job_gold_hr.py --rebuild employee   compare every record of one table, to repair it
"""

from __future__ import annotations

import argparse
import logging

from pyspark.sql import SparkSession
from pyspark.sql import functions as F

from src.sources.hr.tables import PRIMARY_KEYS, TABLES
from src.utils import spark as spark_utils
from src.utils.merge import sync
from src.utils.refusal import start
from src.utils.run_log import get_watermark, job_run, set_watermark

log = logging.getLogger(__name__)
PIPELINE = "hr_history"
SILVER_ONLY = (
    "_is_active",
    "_is_deleted",
    "_valid_to",
    "_batch_id",
    "_created_at",
    "_updated_at",
    "_airflow_run_id",
)


def update_table(spark: SparkSession, table: str, rebuild: bool = False) -> int:
    with job_run(PIPELINE, "gold", table, "job_gold_hr") as counts:
        source, target, keys = f"silver.{table}", f"gold.{table}", list(PRIMARY_KEYS[table])
        if not spark_utils.table_exists(spark, source):
            counts.skipped = True
            return 0
        silver = spark.table(f"lakehouse.{source}")
        done = 0 if rebuild else get_watermark(PIPELINE, "gold", table)
        fresh = silver.where(F.col("_batch_id") > done)
        found = fresh.agg(F.count("*").alias("n"), F.max("_batch_id").alias("last")).first()
        assert found is not None
        if found["n"] == 0:
            counts.skipped = True
            return 0
        counts.read = found["n"]
        touched = fresh.select(*keys).distinct()
        if rebuild and spark_utils.table_exists(spark, target):
            # Include rows that are only in gold, so that they are removed.
            touched = touched.unionByName(spark.table(f"lakehouse.{target}").select(*keys)).distinct()
        touched = touched.cache()
        current = (
            silver.where("_is_active")
            .join(touched, keys, "left_semi")
            .drop(*SILVER_ONLY)
            .withColumn("_updated_at", F.current_timestamp())
            .withColumn("_airflow_run_id", spark_utils.run_id())
        )
        # In a rebuild every column is compared, because a damaged row may still carry the right hash.
        business = [c for c in current.columns if not c.startswith("_")]
        compare = [*business, "_row_hash", "_valid_from"] if rebuild else ["_row_hash", "_valid_from"]
        changes = sync(spark, target, current, keys, compare, touched)
        counts.inserted, counts.updated, counts.deleted = changes.inserted, changes.updated, changes.deleted
        set_watermark(PIPELINE, "gold", table, found["last"])
        touched.unpersist()
        return changes.total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rebuild", choices=TABLES, help="compare every record of this table")
    args = parser.parse_args()
    spark = spark_utils.session("gold_hr")
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lakehouse.gold")
    tables = [args.rebuild] if args.rebuild else TABLES
    changed = spark_utils.for_each_table(tables, lambda t: update_table(spark, t, bool(args.rebuild)))
    spark.stop()
    spark_utils.report(changed)


if __name__ == "__main__":
    start(main)
