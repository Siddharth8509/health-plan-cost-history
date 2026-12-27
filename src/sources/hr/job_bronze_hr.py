"""Landing files -> bronze.<table>: every change, exactly as it arrived, plus where and when it was loaded.

Bronze is append-only. Everything after it can be thrown away and rebuilt from here.
"""

from __future__ import annotations

import argparse
import logging
import re
from collections import defaultdict
from datetime import date, datetime
from functools import reduce

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.window import Window

from src.sources.hr.capture.files import PREFIX, read_copy_notes
from src.sources.hr.tables import PRIMARY_KEYS, TABLES
from src.utils import object_store
from src.utils import spark as spark_utils
from src.utils.merge import create_table
from src.utils.refusal import RefusedError, start
from src.utils.run_log import job_run, loaded_paths, next_batch_id, record_loaded_files

log = logging.getLogger(__name__)
PIPELINE = "hr_history"
LOAD_FILE = re.compile(r"/LOAD(\d+)\.parquet$")
# hr/app/<table>/LOAD00000001.parquet, or hr/app/<table>/2026/12/26/<time>.parquet
FILE = re.compile(rf"{PREFIX}/(\w+)/(?:LOAD\d{{8}}|(\d{{4}})/(\d\d)/(\d\d)/[^/]+)\.parquet")


def table_and_day(key: str) -> tuple[str, date | None]:
    """What the name of a file says. A full copy has no day. Any other name stops everything: skipping it in silence
    would mean that somebody's changes are missing, and nobody knows."""
    found = FILE.fullmatch(key)
    try:
        if found and found[1] in PRIMARY_KEYS:
            return found[1], date(int(found[2]), int(found[3]), int(found[4])) if found[2] else None
    except ValueError:  # 31 February
        pass
    raise RefusedError(
        f"{key} is not a file that we know, so nothing was loaded. Capture writes {PREFIX}/<table>/LOAD00000001.parquet and "
        f"{PREFIX}/<table>/2026/12/26/<time>.parquet, for the tables in tables.py. Find out who put it there, and move it "
        f"out of {PREFIX}/"
    )


def new_files(until: date | None) -> dict[str, list[object_store.StoredFile]]:
    """Files not loaded yet, per table. `until` leaves out files dated later, which is how history is replayed."""
    done = loaded_paths(PIPELINE)
    found: dict[str, list[object_store.StoredFile]] = defaultdict(list)
    for file in object_store.list_files(f"{PREFIX}/"):
        if file.key in done:
            continue
        table, day = table_and_day(file.key)
        if not (until and day and day > until):
            found[table].append(file)
    return found


def read_files(spark: SparkSession, keys: list[str], batch: int) -> list[DataFrame]:
    """The rows of the files. In several parts, newest first, when a column changed its type between them."""
    prefix = object_store.spark_path()
    paths = [prefix + k for k in keys]
    try:
        parts = [spark.read.option("mergeSchema", "true").parquet(*paths)]
    except Exception as error:
        if "CANNOT_MERGE_SCHEMAS" not in str(error):
            raise
        parts = read_by_schema(spark, paths)
    return [
        part.withColumn("_source_file", F.expr(f"substring(_metadata.file_path, {len(prefix) + 1})"))
        .withColumn("_batch_id", F.lit(batch).cast("bigint"))
        .withColumn("_loaded_at", F.current_timestamp())
        .withColumn("_airflow_run_id", spark_utils.run_id())
        for part in parts
    ]


def read_by_schema(spark: SparkSession, paths: list[str]) -> list[DataFrame]:
    """Files with the same columns and types together. The newest come first, so that their type counts."""
    alike: dict[str, list[str]] = defaultdict(list)
    for path in paths:
        alike[spark.read.parquet(path).schema.simpleString()].append(path)

    def newest(part: DataFrame) -> str:
        row = part.agg(F.max("dms_change_seq")).first()
        return "" if row is None or row[0] is None else row[0]

    return sorted((spark.read.parquet(*some) for some in alike.values()), key=newest, reverse=True)


def not_stored_yet(spark: SparkSession, table: str, keys: list[str]) -> list[str]:
    """A crash after the commit but before the bookkeeping would otherwise load a file twice."""
    stored = spark.table(f"lakehouse.bronze.`{table}`").where(F.col("_source_file").isin(keys))
    already = {r[0] for r in stored.select("_source_file").distinct().collect()}
    return [k for k in keys if k not in already]


def in_layout(rows: DataFrame, table: DataFrame) -> DataFrame:
    """The rows with exactly the columns and types of the table."""
    have = {c.lower() for c in rows.columns}
    return rows.select(
        *(
            (F.col(f"`{f.name}`") if f.name.lower() in have else F.lit(None)).cast(f.dataType).alias(f.name)
            for f in table.schema.fields
        )
    )


def moment_of(copy: DataFrame, load_file: str) -> tuple[str, datetime]:
    """The log position and the time at which a full copy was made. The copy of an empty table says it in its file."""
    row = copy.agg(F.max("dms_stream_position"), F.max("dms_timestamp")).first()
    if row is None or row[0] is None:
        return read_copy_notes(object_store.get(load_file))
    return row[0], row[1]


def deletes_for_missing(
    spark: SparkSession, table: str, rows: DataFrame, load_file: str, batch: int
) -> DataFrame:
    """After a resync: records that existed before the new full copy, but that are not in it, were deleted unseen.

    `rows` are the files being loaded now. They count as well: a record can still be waiting in one of them.
    """
    keys = list(PRIMARY_KEYS[table])
    copy = rows.where(F.col("_source_file") == load_file)
    position, moment = moment_of(copy, load_file)
    before = spark.table(f"lakehouse.bronze.`{table}`").unionByName(rows)
    before = before.where(F.col("dms_stream_position") <= position)
    newest = Window.partitionBy(*keys).orderBy(F.desc("dms_change_seq"))
    alive = before.withColumn("_n", F.row_number().over(newest)).where("_n = 1 AND Op <> 'D'").drop("_n")
    return (
        alive.join(copy.select(*keys), keys, "left_anti")
        .withColumn("Op", F.lit("D"))
        .withColumn("dms_timestamp", F.lit(moment))
        .withColumn("dms_stream_position", F.lit(position))
        .withColumn("dms_change_seq", F.lit(f"{position}9999999999"))
        .withColumn("_source_file", F.lit(f"{load_file}#missing"))
        .withColumn("_batch_id", F.lit(batch).cast("bigint"))
        .withColumn("_loaded_at", F.current_timestamp())
        .withColumn("_airflow_run_id", spark_utils.run_id())
    )


def later_copies(keys: list[str]) -> list[str]:
    """The full copies made by a resync, oldest first. Before the very first copy there was nothing to miss."""
    numbers = {k: int(found[1]) for k in keys if (found := LOAD_FILE.search(k))}
    return sorted((k for k, number in numbers.items() if number > 1), key=lambda k: numbers[k])


def add_files(spark: SparkSession, table: str, keys: list[str], batch: int) -> tuple[int, int]:
    """Appends the files in one commit. Returns the number of rows, and how many of them are deletes we added."""
    target = f"bronze.{table}"
    parts = read_files(spark, keys, batch)
    count = sum(part.count() for part in parts)
    if not spark_utils.table_exists(spark, target):
        if count == 0:
            return 0, 0
        create_table(target, parts[0].limit(0))
    for part in parts:
        spark_utils.align_schema(spark, target, part)
    layout = spark.table(f"lakehouse.{target}")
    rows = reduce(DataFrame.unionByName, (in_layout(part, layout) for part in parts))
    added = 0
    for load_file in later_copies(keys):
        missing = in_layout(deletes_for_missing(spark, table, rows, load_file, batch), layout).cache()
        added += missing.count()
        rows = rows.unionByName(missing)
    rows.coalesce(1 if count < 200_000 else 4).writeTo(f"lakehouse.{target}").append()
    return count + added, added


def load_table(spark: SparkSession, table: str, files: list[object_store.StoredFile], batch: int) -> int:
    with job_run(PIPELINE, "bronze", table, "job_bronze_hr") as counts:
        if not files:
            counts.skipped = True
            return 0
        keys = [f.key for f in files]
        if spark_utils.table_exists(spark, f"bronze.{table}"):
            keys = not_stored_yet(spark, table, keys)
        if keys:
            counts.inserted, missing = add_files(spark, table, keys, batch)
            counts.read = counts.inserted
            if missing:
                counts.message = f"{missing} records had disappeared unseen. They got a delete."
        record_loaded_files([(f.key, PIPELINE, table, f.etag, f.size, batch) for f in files])
        return counts.inserted


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--until", type=date.fromisoformat, help="only files dated up to this day")
    args = parser.parse_args()
    spark = spark_utils.session("bronze_hr")
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lakehouse.bronze")
    files = new_files(args.until)
    batch = next_batch_id(PIPELINE) if files else 0
    changed = spark_utils.for_each_table(TABLES, lambda t: load_table(spark, t, files.get(t, []), batch))
    spark.stop()
    spark_utils.report(changed, files=sum(map(len, files.values())))


if __name__ == "__main__":
    start(main)
