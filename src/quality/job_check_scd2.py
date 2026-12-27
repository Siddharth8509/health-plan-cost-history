"""Is the version history correct? Runs after every silver run, before gold is updated.

For every record: at most one active version, no gaps, no overlaps, and nothing that ends before it starts.
Only a delete may leave a gap. The job fails if any rule is broken, so gold never copies a broken history.

python job_check_scd2.py         only tables with new versions, every hour
python job_check_scd2.py --all   every table, once a day: damage done by hand comes without a new batch
"""

from __future__ import annotations

import argparse
import logging

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.window import Window

from src.sources.hr.tables import PRIMARY_KEYS, TABLES
from src.utils import spark as spark_utils
from src.utils.refusal import start
from src.utils.run_log import get_watermark, job_run, record_check, set_watermark

log = logging.getLogger(__name__)
PIPELINE = "hr_history"
END_OF_TIME = "9999-12-31 00:00:00"

# Each rule is true for a version that breaks it.
RULES = {
    "two_active_versions": "_active_count > 1",
    "ends_before_it_starts": "_valid_to < _valid_from",
    "active_but_not_the_last": "_is_active AND _next_from IS NOT NULL",
    "active_but_has_an_end": f"_is_active AND _valid_to <> TIMESTAMP '{END_OF_TIME}'",
    "last_but_neither_active_nor_deleted": "_next_from IS NULL AND NOT _is_active AND NOT _is_deleted",
    "gap_without_a_delete": "_next_from > _valid_to AND NOT _is_deleted",
    "overlap": "_next_from < _valid_to",
    "same_change_twice": "_copies > 1",
}


def broken_versions(silver: DataFrame, keys: list[str]) -> dict[str, int]:
    """The number of versions that break each rule, plus the number of versions looked at."""
    record = Window.partitionBy(*keys)
    versions = silver.select(
        "_valid_from",
        "_valid_to",
        "_is_active",
        "_is_deleted",
        F.lead("_valid_from").over(record.orderBy("_change_seq")).alias("_next_from"),
        F.count_if("_is_active").over(record).alias("_active_count"),
        F.count("*").over(Window.partitionBy(*keys, "_change_seq")).alias("_copies"),
    )
    any_rule = " OR ".join(f"coalesce({rule}, false)" for rule in RULES.values())
    row = versions.agg(
        F.count("*").alias("checked"),
        F.count_if(F.col("_next_from").isNull()).alias("records"),
        F.count_if("_is_active").alias("active"),
        F.count_if(F.expr(any_rule)).alias("broken"),
        *(F.count_if(F.expr(rule)).alias(name) for name, rule in RULES.items()),
    ).first()
    assert row is not None
    return row.asDict()


def check_table(spark: SparkSession, table: str, everything: bool = False) -> int:
    if not spark_utils.table_exists(spark, f"silver.{table}"):
        return 0
    latest = get_watermark(PIPELINE, "silver", table)
    if not everything and latest == get_watermark(PIPELINE, "check", table):
        return 0  # nothing new since the last time it passed
    found = broken_versions(spark.table(f"lakehouse.silver.`{table}`"), list(PRIMARY_KEYS[table]))
    details = {rule: found[rule] for rule in RULES if found[rule]}
    numbers = {name: found[name] for name in ("records", "active")}  # for the dashboard
    record_check("scd2_valid", table, found["checked"], found["broken"], details=numbers | details)
    if found["broken"]:
        log.error("silver.%s: %d broken versions: %s", table, found["broken"], details)
    else:
        set_watermark(PIPELINE, "check", table, latest)
    return found["broken"]


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--all", action="store_true", help="also tables without new versions")
    args = parser.parse_args()
    spark = spark_utils.session("check_scd2")
    with job_run(PIPELINE, "check", "scd2_valid", "job_check_scd2") as counts:
        broken = spark_utils.for_each_table(TABLES, lambda t: check_table(spark, t, args.all))
        counts.rejected = broken
        if broken:
            raise RuntimeError(f"{broken} versions break the history rules. See ops.data_check.")
    spark.stop()
    spark_utils.report(0)


if __name__ == "__main__":
    start(main)
