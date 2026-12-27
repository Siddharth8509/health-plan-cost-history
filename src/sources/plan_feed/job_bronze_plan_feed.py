"""Vendor CSV files -> bronze.cdc_<file>: every delivery, with the period in which it was the current one.

The vendor always sends complete files for a state and plan year. A new delivery therefore closes the previous
one for that state and year and nothing else. A file that is byte for byte the same as the last one is skipped.

Because a delivery replaces everything, a bad one does a lot of damage. So all files of a day are looked at before
anything of that day is written, with the rules in delivery.py.
"""

from __future__ import annotations

import argparse
import csv
import io
import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date
from typing import Any

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import StringType, StructField, StructType
from pyspark.sql.window import Window

from src.sources.plan_feed.delivery import (
    LANDING,
    TOOL,
    Delivery,
    accepted_loss,
    business_today,
    check,
    content_of,
    date_problem,
    deliveries,
    delivery_before,
    loaded_files,
    newest_loaded,
    parts,
)
from src.sources.plan_feed.schema import FILES, KEYS
from src.utils import object_store, settings
from src.utils import spark as spark_utils
from src.utils.merge import sync
from src.utils.refusal import RefusedError, start
from src.utils.run_log import job_run, next_batch_id, record_check, record_loaded_files, record_rejected

log = logging.getLogger(__name__)
PIPELINE, JOB = "plan_feed", "job_bronze_plan_feed"
END_OF_TIME = "9999-12-31 00:00:00"


# ---------------------------------------------------------------------- may this delivery be loaded?
def new_deliveries(
    stored: Iterable[Delivery], loaded: Mapping[str, str], until: date | None
) -> dict[date, dict[str, list[Delivery]]]:
    """Files not loaded yet, per delivery day and file name, oldest day first."""
    found: dict[date, dict[str, list[Delivery]]] = defaultdict(lambda: defaultdict(list))
    for d in stored:
        if d.file.key not in loaded:
            if until is None or d.delivered <= until:
                found[d.delivered][d.name].append(d)
        elif loaded[d.file.key] != d.file.etag:
            raise RefusedError(
                f"{d.file.key} was loaded before, and now has other content. A loaded file never changes: move it away "
                f"with {TOOL} --set-aside {d.delivered}, and store the correction under a new date"
            )
    return {day: dict(found[day]) for day in sorted(found)}


def reasons_to_refuse(
    day: date, stored: list[Delivery], loaded: Mapping[str, str]
) -> tuple[dict[str, list[str]], dict[str, Any]]:
    """Per state and year why this delivery can't be loaded, and everything that is worth keeping about it."""
    refused, details = {}, {}
    newest, today = newest_loaded(loaded), business_today()
    for (year, state), files in parts(stored, day).items():
        if all(d.file.key in loaded for d in files.values()):
            continue  # judged and loaded before, and now another state of the same day follows
        report = check(content_of(files), content_of(delivery_before(stored, day, year, state)))
        accepted = accepted_loss(day, state, year) if report.losses else None
        reasons = report.stops(accepted is not None)
        if problem := date_problem(day, newest.get((year, state)), today):
            reasons = [problem, *reasons]
        if reasons:
            refused[f"{state} {year}"] = reasons
        details[f"{state} {year}"] = {
            "refused": reasons, "accepted": accepted, "look_at": report.look_at, "facts": report.facts,
        }  # fmt: skip
    return refused, details


def check_day(day: date, stored: list[Delivery], loaded: Mapping[str, str]) -> None:
    """Looks at all files of a day. Stops the load, and says why everywhere people look, if one state isn't right."""
    with job_run(PIPELINE, "check", "plan_files", JOB) as counts:
        refused, details = reasons_to_refuse(day, stored, loaded)
        counts.read = sum(d.delivered == day for d in stored)
        found = {"delivered": str(day), **details}
        record_check("delivery_complete", "plan_files", len(details), len(refused), details=found)
        if refused:
            reasons = "; ".join(f"{key}: {', '.join(why)}" for key, why in refused.items())
            raise RefusedError(
                f"The delivery of {day} is refused, and nothing of it was loaded. {reasons}. "
                f"What to do: {TOOL} --stored {day}"
            )


# ---------------------------------------------------------------------- loading it
def previous_checksums(loaded: Mapping[str, str], name: str) -> dict[tuple[str, int], str]:
    """The checksum of the newest loaded file per state and year."""
    known = [
        d for path in sorted(loaded) if (d := Delivery.of(object_store.StoredFile(path, loaded[path], 0)))
    ]
    return {(d.state, d.year): d.file.etag for d in known if d.name == name}


def header(delivery: Delivery) -> list[str]:
    """The columns of a file, in its own order. That they are the right ones was checked before."""
    s = settings.storage()
    start = object_store.client().get_object(
        Bucket=s.landing_bucket, Key=delivery.file.key, Range="bytes=0-16383"
    )
    return next(csv.reader(io.StringIO(start["Body"].read().decode("utf-8-sig", errors="ignore"))))


def read(spark: SparkSession, files: list[Delivery], batch: int) -> DataFrame:
    name = files[0].name
    headers = {tuple(header(d)) for d in files}
    if len(headers) > 1:
        raise RefusedError(f"{name}: files of one delivery have their columns in a different order")
    prefix = f"s3a://{settings.storage().landing_bucket}/"
    schema = StructType([StructField(c, StringType()) for c in headers.pop()])
    path = F.expr(f"substring(_metadata.file_path, {len(prefix) + 1})")
    folder = F.split(F.col("_source_file"), "/")
    return (
        spark.read.schema(schema)
        .option("header", "true")
        .option("multiLine", "true")
        .option("escape", '"')
        .csv([prefix + d.file.key for d in files])
        .withColumn("_source_file", path)
        .select(
            folder[3].alias("state"),
            folder[2].cast("int").alias("year"),
            *(F.nullif(F.trim(F.col(f"`{c}`")), F.lit("")).alias(c) for c in FILES[name]),
            folder[1].cast("timestamp").alias("_valid_from"),
            F.lit(END_OF_TIME).cast("timestamp").alias("_valid_to"),
            F.lit(True).alias("_is_active"),
            "_source_file",
            F.lit(batch).cast("bigint").alias("_batch_id"),
            F.current_timestamp().alias("_loaded_at"),
            spark_utils.run_id().alias("_airflow_run_id"),
        )
    )


def keep_valid(rows: DataFrame, name: str) -> tuple[DataFrame, int]:
    """Refuses and reports lines without a key, repeated lines, and lines that contradict each other.

    `usable_lines` in delivery.py does the same, to say beforehand what will be left.
    """
    keys = ["state", "year", *KEYS[name]]
    has_key = F.concat_ws("", *(F.when(F.col(k).isNull(), "x") for k in KEYS[name])) == ""
    same_key = Window.partitionBy(*keys)
    content = F.to_json(F.struct(*(c for c in rows.columns if not c.startswith("_"))))
    # Of equal lines one stays. If they differ nobody knows which one is right, and a guess could be a wrong price.
    marked = (
        rows.withColumn("_has_key", has_key)
        .withColumn("_content", content)
        .withColumn("_differ", F.min("_content").over(same_key) != F.max("_content").over(same_key))
        .withColumn("_n", F.row_number().over(same_key.orderBy("_source_file")))
        .cache()
    )
    refused = 0
    for reason, bad in (
        ("no key", ~F.col("_has_key")),
        ("different lines for the same key", F.col("_has_key") & F.col("_differ")),
        ("same line twice in one file", F.col("_has_key") & ~F.col("_differ") & (F.col("_n") > 1)),
    ):
        count = marked.where(bad).count()
        if count:
            example = marked.where(bad).select(*keys, "_source_file").first()
            record_rejected(PIPELINE, f"cdc_{name}", reason, count, str(example and example.asDict()))
            refused += count
    good = F.col("_has_key") & ~F.col("_differ") & (F.col("_n") == 1)
    return marked.where(good).drop("_has_key", "_content", "_differ", "_n"), refused


def all_versions(known: DataFrame, rows: DataFrame, delivered: date) -> DataFrame:
    """Everything the vendor ever said about these states and years: the older versions, closed, and the new rows.

    An attempt that stopped halfway may have written rows of this same delivery. The file replaces those. Closing
    them, as if they were an older delivery, would give one plan two versions with the same start.
    """
    moment = F.lit(str(delivered)).cast("timestamp")
    older = known.where(F.col("_valid_from") < moment)
    closed = older.withColumn("_valid_to", F.when(F.col("_is_active"), moment).otherwise(F.col("_valid_to")))
    return closed.withColumn("_is_active", F.lit(False)).unionByName(rows)


def load(
    spark: SparkSession, name: str, files: list[Delivery], before: Mapping[tuple[str, int], str], batch: int
) -> int:
    with job_run(PIPELINE, "bronze", f"cdc_{name}", JOB) as counts:
        fresh = [d for d in files if before.get((d.state, d.year)) != d.file.etag]
        if fresh:
            target = f"bronze.cdc_{name}"
            rows, counts.rejected = keep_valid(read(spark, fresh, batch), name)
            scope = spark.createDataFrame(
                [(d.state, d.year) for d in fresh], "state string, year int"
            ).distinct()
            wanted = rows
            if spark_utils.table_exists(spark, target):
                known = spark.table(f"lakehouse.{target}").join(
                    F.broadcast(scope), ["state", "year"], "left_semi"
                )
                wanted = all_versions(known, rows, fresh[0].delivered)
            keys = ["state", "year", *KEYS[name], "_valid_from"]
            changes = sync(spark, target, wanted, keys, ["_is_active", "_valid_to", *FILES[name]], scope)
            counts.inserted, counts.updated, counts.deleted = (
                changes.inserted,
                changes.updated,
                changes.deleted,
            )
            counts.read = counts.inserted + counts.rejected
        counts.skipped = not fresh
        counts.message = f"{len(files) - len(fresh)} of {len(files)} files were the same as last time"
        record_loaded_files([(d.file.key, PIPELINE, name, d.file.etag, d.file.size, batch) for d in files])
        return counts.changed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--until", type=date.fromisoformat, help="only deliveries up to this day")
    args = parser.parse_args()
    spark = spark_utils.session("bronze_plan_feed")
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lakehouse.bronze")
    with job_run(PIPELINE, "check", "plan_files", JOB) as counts:
        stored = deliveries(object_store.list_files(LANDING))
        found = new_deliveries(stored, loaded_files(), args.until)
        counts.read, counts.skipped = len(stored), not found
        counts.message = f"{len(found)} new deliveries" if found else "no new files"
    changed = files = 0
    # Deliveries go in one by one, because each closes the one before it.
    for day, names in found.items():
        loaded = loaded_files()
        check_day(day, stored, loaded)
        batch = next_batch_id(PIPELINE)
        log.info("Delivery of %s: %d files", day, sum(map(len, names.values())))
        changed += spark_utils.for_each_table(
            names, lambda n, b=batch, g=names, k=loaded: load(spark, n, g[n], previous_checksums(k, n), b)
        )
        files += sum(map(len, names.values()))
    spark.stop()
    spark_utils.report(changed, files=files)


if __name__ == "__main__":
    start(main)
