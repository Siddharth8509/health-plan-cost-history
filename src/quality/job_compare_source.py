"""Does gold equal the HR database, row for row and column for column? And does our history agree with the
change log that the application keeps itself?

Postgres is read as text and turned into the lake's types by Spark. That is on purpose a different road than
the one the pipeline takes, so a conversion mistake in the pipeline can't hide here.

It also tells when the HR system has a column that nobody has looked at yet, or lacks one that we know.

One column is left out: updated_at. Saving a record without changing it makes no new version, so gold keeps the
time of the last real change. The result of the check names every column that was left out.
"""

from __future__ import annotations

import argparse
import io
import logging
import re
import time
from collections.abc import Mapping
from functools import reduce
from typing import Any

import pyarrow as pa
import pyarrow.csv as pa_csv
from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import DataType, DecimalType, DoubleType, LongType, StringType
from pyspark.sql.window import Window

from src.sources.hr.capture.service import SLOT, lsn_to_int
from src.sources.hr.job_bronze_hr import new_files
from src.sources.hr.personal import coder
from src.sources.hr.tables import NOT_BUSINESS_COLUMNS, PRIMARY_KEYS, SCHEMA, TABLES, known_columns
from src.utils import object_store, settings
from src.utils import spark as spark_utils
from src.utils.postgres import connection, query
from src.utils.refusal import start
from src.utils.run_log import get_watermark, job_run, record_check

log = logging.getLogger(__name__)
HISTORY_START = "2026-01-01 00:00:00"
# What the application writes to its own change log, and where the employee table has it.
LOGGED = {
    "residential_address": "address",
    **{c: c for c in ("fips_code", "county_resolution_source", "zip_code", "state", "rating_area", "wage_type",
                      "employment_type", "class", "custom_class_category")},
}  # fmt: skip


def read_source(table: str) -> tuple[pa.Table, dict[str, str], int]:
    """The whole table as text, the Postgres type of each column, and the log position at which it was read."""
    with connection(settings.source_db("capture")) as conn, conn.cursor() as cur:
        cur.execute("SET TIME ZONE 'UTC'")
        cur.execute(
            """SELECT a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a
               WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum""",
            (f'{SCHEMA}."{table}"',),
        )
        types = dict(cur.fetchall())
        select = ", ".join(f'"{c}"::text AS "{c}"' for c in types)
        content = io.BytesIO()
        cur.copy_expert(
            f"COPY (SELECT {select} FROM {SCHEMA}.\"{table}\") TO STDOUT WITH (FORMAT csv, HEADER, NULL '\\N')",
            content,
        )
        cur.execute("SELECT pg_current_wal_lsn()::text")
        position = lsn_to_int(cur.fetchone()[0])
    content.seek(0)
    rows = pa_csv.read_csv(
        content,
        parse_options=pa_csv.ParseOptions(newlines_in_values=True),
        convert_options=pa_csv.ConvertOptions(
            column_types={c: pa.string() for c in types},
            null_values=["\\N"],
            strings_can_be_null=True,
            quoted_strings_can_be_null=False,
        ),
    )
    return rows, types, position


def comparable_type(pg_type: str, in_gold: DataType | None) -> DataType:
    """The type in which a column is compared: a number in the source's own type, anything else in gold's.

    In gold's type, a number that gold has rounded would be rounded here as well, and look equal.
    """
    if in_gold is None or isinstance(in_gold, StringType):
        return StringType()
    if found := re.fullmatch(r"numeric(?:\((\d+),(\d+)\))?", pg_type):
        return DecimalType(int(found[1] or 38), int(found[2] or 10))
    if pg_type in ("bigint", "integer", "smallint"):
        return LongType()
    return DoubleType() if pg_type in ("double precision", "real") else in_gold


def in_lake_types(table: str, source: DataFrame, gold: DataFrame, pg_types: Mapping[str, str]) -> DataFrame:
    """Source text turned into types that can be compared with gold, and personal numbers into their codes.

    `_unreadable` lists the columns whose text has no value in the lake, such as the date 'infinity'.
    """
    codes = {c: code for c in source.columns if (code := coder(table, c, pg_types[c]))}
    key = settings.pii_hash_key() if codes else b""
    in_gold = {f.name: f.dataType for f in gold.schema.fields}
    columns, unreadable = [], []
    for c in source.columns:
        text = F.col(f"`{c}`")
        if c in codes:
            code = F.udf(lambda v, code=codes[c]: None if v is None else code(v, key), StringType())
            columns.append(code(text).alias(c))
            continue
        value = text.try_cast(comparable_type(pg_types[c], in_gold.get(c)))
        columns.append(value.alias(c))
        unreadable.append(F.when(text.isNotNull() & value.isNull(), F.lit(c)))
    return source.select(*columns, F.array_compact(F.array(*unreadable)).alias("_unreadable"))


def differences(source: DataFrame, gold: DataFrame, keys: list[str]) -> DataFrame:
    """One row per record that isn't equal, with the names of the columns that differ.

    A column that gold doesn't have counts as empty there, so every record with a value in it differs.
    """
    left_out = {*keys, *NOT_BUSINESS_COLUMNS, "_unreadable"}
    compared = [c for c in source.columns if c not in left_out]
    s, g = (
        source.withColumn("_there", F.lit(True)).alias("s"),
        gold.withColumn("_there", F.lit(True)).alias("g"),
    )
    on = reduce(lambda a, b: a & b, (F.col(f"s.`{k}`") == F.col(f"g.`{k}`") for k in keys))

    def differs(column: str) -> Column:
        ours = F.col(f"g.`{column}`") if column in gold.columns else F.lit(None)
        equal = F.col(f"s.`{column}`").eqNullSafe(ours) & ~F.array_contains("s._unreadable", column)
        return F.when(~equal, F.lit(column))

    return (
        s.join(g, on, "full_outer")
        .select(
            *(F.coalesce(F.col(f"s.`{k}`"), F.col(f"g.`{k}`")).alias(k) for k in keys),
            F.when(F.col("g._there").isNull(), F.array(F.lit("(missing in gold)")))
            .when(F.col("s._there").isNull(), F.array(F.lit("(only in gold)")))
            .otherwise(F.array_compact(F.array(*map(differs, compared))))
            .alias("_differs"),
        )
        .where(F.size("_differs") > 0)
    )


def wait_for_capture(position: int, seconds: int = 90) -> bool:
    """True once every change up to `position` is stored as a file. False if capture isn't keeping up."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = query(
            settings.ops_db(), "SELECT confirmed_lsn FROM ops.capture_status WHERE slot_name = %s", (SLOT,)
        )
        if found and found[0][0] >= position:
            return True
        time.sleep(3)
    return False


def on_their_way(
    spark: SparkSession, table: str, keys: list[str], silver_done: int, gold_done: int
) -> DataFrame | None:
    """The records with a change that gold doesn't have yet. Those aren't wrong, only newer.

    A change waits in a file, then in bronze until silver has read it, then in silver until gold has. The files
    are looked up first: one that is loaded while we look is then found in bronze.
    """
    parts = []
    if files := [object_store.spark_path(f.key) for f in new_files(None).get(table, [])]:
        parts.append(spark.read.parquet(*files).select(*keys))
    for layer, done in (("bronze", silver_done), ("silver", gold_done)):
        if spark_utils.table_exists(spark, f"{layer}.{table}"):
            rows = spark.table(f"lakehouse.{layer}.`{table}`")
            parts.append(rows.where(F.col("_batch_id") > done).select(*keys))
    return reduce(DataFrame.unionByName, parts).distinct() if parts else None


def check_columns(table: str, rows: pa.Table, types: Mapping[str, str]) -> None:
    """Tells of a column that the HR system has and we don't know, and of one that it no longer has.

    A new one has been loaded all the same. The check fails until somebody has decided whether it is personal and
    has added it to ddl/schema.sql. `coded` are the new ones in which something looks like a personal number.
    """
    known = known_columns(table)
    new = {c: kind for c, kind in types.items() if c not in known}
    gone = sorted(known - types.keys())
    codes = {c: code for c, kind in new.items() if (code := coder(table, c, kind))}
    coded = [c for c, code in codes.items() if any(v and code(v, b"any") != v for v in rows[c].to_pylist())]
    if new or gone:
        log.warning("%s: new columns %s, no longer there %s", table, new, gone)
    details = {"new": new, "coded": coded, "gone": gone} if new or gone else None
    record_check("known_columns", table, len(types), len(new) + len(gone), details=details)


def compare_table(spark: SparkSession, table: str, results: dict[str, Any] | None = None) -> int:
    """Returns the number of records that differ. What was compared is added to `results`."""
    keys = list(PRIMARY_KEYS[table])
    # Before anything else: whatever the hourly run does while we compare gets a higher number than these.
    done = [get_watermark("hr_history", layer, table) for layer in ("silver", "gold")]
    rows, types, position = read_source(table)
    check_columns(table, rows, types)
    if not spark_utils.table_exists(spark, f"gold.{table}"):
        # An empty table never gets that far. One with rows should, unless they are on their way.
        newer = on_their_way(spark, table, keys, *done)
        waiting = newer is not None and not newer.isEmpty()
        failed, skipped = (0, rows.num_rows) if waiting else (rows.num_rows, 0)
        record_check("source_vs_gold", table, rows.num_rows, failed, skipped)
        return failed
    gold = spark.table(f"lakehouse.gold.`{table}`")
    left_out = [c for c in types if c in NOT_BUSINESS_COLUMNS]
    details: dict[str, Any] = {"columns_compared": len(types) - len(left_out), "left_out": left_out}
    if missing := [c for c in types if c not in gold.columns]:
        details["not_in_gold"] = missing
        log.warning("%s: gold doesn't have the columns %s", table, ", ".join(missing))
    if results is not None:
        results[table] = details
    wrong = differences(in_lake_types(table, spark.createDataFrame(rows), gold, types), gold, keys).cache()
    failed, skipped = wrong.count(), 0
    if failed and wait_for_capture(position):
        newer = on_their_way(spark, table, keys, *done)
        if newer is not None:
            remaining = wrong.join(newer, keys, "left_anti").cache()
            skipped, failed, wrong = failed - remaining.count(), remaining.count(), remaining
    if failed:
        examples = wrong.limit(5).collect()
        details["examples"] = [
            {"key": [str(r[k]) for k in keys], "differs": list(r["_differs"])} for r in examples
        ]
        log.error("%s: %d records differ, for example %s", table, failed, details["examples"][0])
    record_check("source_vs_gold", table, rows.num_rows, failed, skipped, details)
    return failed


def in_words(results: Mapping[str, Any]) -> str:
    """What was compared and what wasn't, for the run log."""
    compared = sum(r["columns_compared"] for r in results.values())
    without = sum(bool(r["left_out"]) for r in results.values())
    return (
        f"{compared} columns of {len(results)} tables compared. Left out: {', '.join(sorted(NOT_BUSINESS_COLUMNS))} "
        f"in {without} tables, because saving a record without a change makes no new version."
    )


def history_differences(log_versions: DataFrame, employee_versions: DataFrame) -> tuple[int, int]:
    """Compares each entry of the application's log with our version of that moment. Gives (checked, wrong)."""
    last_of_moment = Window.partitionBy("employee_id", "_valid_from").orderBy(F.desc("_change_seq"))
    entries = (
        log_versions.where(F.col("event_timestamp") >= F.lit(HISTORY_START).cast("timestamp"))
        .withColumn("_n", F.row_number().over(last_of_moment))
        .where("_n = 1")
        .alias("l")
    )
    v = employee_versions.alias("v")
    # An entry and the change it describes are saved in one transaction, so they carry the same time.
    at_that_moment = (F.col("l._valid_from") >= F.col("v._valid_from")) & (
        F.col("l._valid_from") < F.col("v._valid_to")
    )
    # They also have the same place in the log. That goes first, because a clock can jump back.
    saved_together = F.substring("l._change_seq", 1, 20) == F.substring("v._change_seq", 1, 20)
    of_that_moment = (F.col("l.employee_id") == F.col("v.id")) & (saved_together | at_that_moment)
    best = Window.partitionBy("l.employee_id", "l._valid_from").orderBy(
        F.desc(saved_together), F.desc("v._change_seq")
    )
    equal = reduce(
        lambda a, b: a & b,
        (F.col(f"l.`{ours}`").eqNullSafe(F.col(f"v.`{theirs}`")) for ours, theirs in LOGGED.items()),
    )
    row = (
        entries.join(v, of_that_moment, "left")
        .select(F.row_number().over(best).alias("_n"), (F.col("v.id").isNull() | ~equal).alias("_wrong"))
        .where("_n = 1")
        .agg(F.count("*").alias("checked"), F.count_if("_wrong").alias("wrong"))
        .first()
    )
    assert row is not None
    return row["checked"], row["wrong"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tables", nargs="*", choices=TABLES, default=TABLES)
    args = parser.parse_args()
    spark = spark_utils.session("compare_source")
    with job_run("quality", "check", "source_vs_gold", "job_compare_source") as counts:
        results: dict[str, Any] = {}
        failed = spark_utils.for_each_table(args.tables, lambda t: compare_table(spark, t, results))
        counts.message = in_words(results)
        if "employee_change_log" in args.tables:
            checked, wrong = history_differences(
                spark.table("lakehouse.silver.employee_change_log"), spark.table("lakehouse.silver.employee")
            )
            record_check("history_vs_app_log", "employee", checked, wrong)
            failed += wrong
        counts.rejected = failed
        if failed:
            raise RuntimeError(
                f"{failed} records differ. See ops.data_check, or the page Accuracy in Grafana."
            )
    spark.stop()
    spark_utils.report(0)


if __name__ == "__main__":
    start(main)
