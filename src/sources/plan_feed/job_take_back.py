"""Takes back a delivery that was loaded, as if it had never come.

    src/sources/plan_feed/job_take_back.py 2027-12-20      then run dag_plan_feed

For a delivery under a wrong date. The newest date wins, so after one dated next year every correction is refused as
older. A wrong price or plan needs none of this: a corrected delivery under a later date replaces it.

In bronze the rows of the delivery go, and the versions that it closed are open again. Its files move to refused/. The
next run builds silver and gold from what is left, and checks it as always. Lists that people have already decided on
stay as they are. A state and year of which this was the only delivery keeps its plans until the right one is loaded.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import date

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from src.sources.plan_feed.current import bronze, scope
from src.sources.plan_feed.delivery import LANDING, Delivery, loaded_files, move_away, newest_loaded
from src.sources.plan_feed.rebuild import forget, stop_while_running
from src.sources.plan_feed.schema import FILES, KEYS, PIPELINE
from src.utils import object_store, settings
from src.utils import spark as spark_utils
from src.utils.merge import sync
from src.utils.object_store import StoredFile
from src.utils.postgres import execute
from src.utils.refusal import start
from src.utils.run_log import job_run

END_OF_TIME = "9999-12-31 00:00:00"


def without(known: DataFrame, day: date) -> DataFrame:
    """All versions as they were before the delivery of this day."""
    moment = F.lit(str(day)).cast("timestamp")
    closed_by_it = F.col("_valid_to") == moment
    return (
        known.where(F.col("_valid_from") != moment)
        .withColumn("_is_active", F.col("_is_active") | closed_by_it)
        .withColumn("_valid_to", F.when(closed_by_it, F.lit(END_OF_TIME).cast("timestamp")).otherwise(F.col("_valid_to")))
    )  # fmt: skip


def take_back_table(spark: SparkSession, name: str, states: Sequence[tuple[str, int]], day: date) -> int:
    with job_run(PIPELINE, "bronze", f"cdc_{name}", "job_take_back") as counts:
        area = scope(spark, states)
        known = bronze(spark, name).join(area, ["state", "year"], "left_semi")
        keys = ["state", "year", *KEYS[name], "_valid_from"]
        changes = sync(
            spark, f"bronze.cdc_{name}", without(known, day), keys, ["_is_active", "_valid_to"], area
        )
        counts.updated, counts.deleted = changes.updated, changes.deleted
        counts.message = f"the delivery of {day} was taken back"
        return changes.total


def take_back(spark: SparkSession, day: date) -> int:
    loaded = loaded_files()
    known = [Delivery.of(StoredFile(path, etag, 0)) for path, etag in loaded.items()]
    files = [d for d in known if d and d.delivered == day]
    if not files:
        raise RuntimeError(f"No delivery of {day} was loaded")
    states, newest = sorted({(d.state, d.year) for d in files}), newest_loaded(loaded)
    if later := [f"{s} {y} has one of {newest[y, s]}" for s, y in states if newest[y, s] > day]:
        raise RuntimeError(f"Only the newest delivery can be taken back. {', '.join(later)}")
    stop_while_running()
    # The order matters if this breaks off. The files go first, or the next night would load them again. The note that
    # they were loaded goes last, because that is how the same command finds out what is left to do.
    for file in object_store.list_files(f"{LANDING}{day}/"):
        found = Delivery.of(file)
        # Also those that weren't loaded, because the load broke off: without the others they are of no use.
        if found and (found.state, found.year) in states:
            move_away(file)
    changed = sum(take_back_table(spark, name, states, day) for name in FILES)
    forget()
    execute(
        settings.ops_db(),
        "DELETE FROM ops.loaded_file WHERE pipeline = %s AND path = ANY(%s)",
        (PIPELINE, [d.file.key for d in files]),
    )
    return changed


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "day", type=date.fromisoformat, help="the date of the delivery, for example 2027-12-20"
    )
    args = parser.parse_args()
    spark = spark_utils.session("take_back")
    changed = take_back(spark, args.day)
    spark.stop()
    spark_utils.report(changed)


if __name__ == "__main__":
    start(main)
