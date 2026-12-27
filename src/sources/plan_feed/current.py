"""Which vendor rows count today, and which states and years have news. Shared by the silver and gold jobs.

A delivery goes through three gates, and every gate remembers the last batch that passed it (`ops.watermark`):

    bronze -> silver tables -> the check on the number of plans -> gold tables

Gold only takes batches that passed the check. So whatever is wrong with a delivery, the plans, prices and costs that
people see stay the last good ones.
"""

from __future__ import annotations

from collections.abc import Sequence

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.window import Window

from src.sources.plan_feed.schema import KEYS, PIPELINE
from src.utils.run_log import get_watermark

CHECK = "plan_counts"
# The silver tables, and the vendor files that each of them is made of.
PRICE_FILES = ("plans", "pricings", "zip_counties", "service_area_zip_counties", "counties")
SILVER: dict[str, tuple[str, ...]] = {
    "dim_plans": ("plans",),
    "plan_benefit_design": ("plans",),
    "plan_pricing_detailed": PRICE_FILES,
}

COSTS = "expected_oop"
CATALOGUE = ("medical_plans", "plan_benefits_standardized", "plan_pricing_zip")


def bronze(spark: SparkSession, name: str) -> DataFrame:
    return spark.table(f"lakehouse.bronze.cdc_{name}")


def latest_batch(spark: SparkSession, files: Sequence[str]) -> int:
    return max(r[0] or 0 for f in files for r in bronze(spark, f).agg(F.max("_batch_id")).collect())


def silver_batches() -> dict[str, int]:
    """How far each silver table is."""
    return {table: get_watermark(PIPELINE, "silver", table) for table in SILVER}


def silver_is_complete(spark: SparkSession) -> int:
    """The last batch in silver. Stops if a table lags behind bronze: its rows don't belong to those of the others."""
    done = silver_batches()
    if behind := [t for t, files in SILVER.items() if done[t] < latest_batch(spark, files)]:
        raise RuntimeError(
            f"{', '.join(behind)}: not built from the last delivery yet. Run the silver jobs first"
        )
    return max(done.values())


def checked_batch() -> int:
    """The last batch that passed the check. Stops if silver already holds something newer: gold would copy it."""
    checked = get_watermark(PIPELINE, "check", CHECK)
    if newer := [table for table, batch in silver_batches().items() if batch > checked]:
        raise RuntimeError(
            f"{', '.join(newer)}: holds a delivery that didn't pass the check {CHECK}. Gold stays as it is"
        )
    return checked


def gold_behind() -> list[str]:
    """The tables of the catalogue that are older than the expected costs.

    The costs are written first, and every table by itself. If the catalogue fails after that, gold has the costs of the new
    delivery and the plans and prices of the one before. Each is right by itself, but they must not be compared.
    """
    costs = get_watermark(PIPELINE, "gold", COSTS)
    return [table for table in CATALOGUE if get_watermark(PIPELINE, "gold", table) < costs]


def states_with_news(
    spark: SparkSession, files: Sequence[str], after: int, up_to: int | None = None
) -> list[tuple[str, int]]:
    """States and years with rows from a batch after the one, up to and including the other."""
    found: set[tuple[str, int]] = set()
    for f in files:
        rows = bronze(spark, f).where(F.col("_batch_id") > after)
        if up_to is not None:
            rows = rows.where(F.col("_batch_id") <= up_to)
        found.update((r["state"], r["year"]) for r in rows.select("state", "year").distinct().collect())
    return sorted(found)


def news_for_silver(spark: SparkSession, table: str) -> list[tuple[str, int]]:
    """What a silver table has to build: everything new, and again what didn't pass the check last time.

    A failed check often means that the code couldn't read something. After the repair the same delivery has to
    be read once more, although the table was already built from it.
    """
    done = min(get_watermark(PIPELINE, "silver", table), get_watermark(PIPELINE, "check", CHECK))
    return states_with_news(spark, SILVER[table], after=done)


def scope(spark: SparkSession, states: Sequence[tuple[str, int]]) -> DataFrame:
    return F.broadcast(spark.createDataFrame(list(states), "state string, year int"))


def newest_plans(spark: SparkSession, states: Sequence[tuple[str, int]]) -> DataFrame:
    """The last known version of every plan, also of plans the vendor has withdrawn since.

    Past months were priced with withdrawn plans, so they stay, with the day on which they ended.
    """
    of_plan = Window.partitionBy("state", "year", *KEYS["plans"])
    return (
        bronze(spark, "plans")
        .join(scope(spark, states), ["state", "year"], "left_semi")
        .withColumn("_n", F.row_number().over(of_plan.orderBy(F.desc("_valid_from"))))
        .withColumn("_first_delivered", F.min("_valid_from").over(of_plan))
        .where("_n = 1")
        .drop("_n")
        .withColumn("available_from", F.to_date("_first_delivered"))
        .withColumn("available_to", F.when(~F.col("_is_active"), F.to_date("_valid_to")))
        .drop("_first_delivered")
    )
