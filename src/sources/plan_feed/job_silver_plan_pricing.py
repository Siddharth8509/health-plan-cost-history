"""Five vendor files -> silver.plan_pricing_detailed: what a plan costs per month, by ZIP, county and age.

    plans -> pricings            (by plan)
          -> zip_counties        (by rating area: which addresses have this price)
          -> service_area_zips   (by service area: is the plan sold at this address?)
          -> counties            (for the name)

A ZIP code can lie in two counties with different prices, so county is part of the key everywhere.

Every plan is priced with what the vendor said on one day: today, or the last day on which a withdrawn plan was sold.
An insurer that leaves a region disappears from the plans, the prices and the addresses at once. People were insured
with it, so its last prices have to stay.
"""

from __future__ import annotations

import argparse
import logging

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from src.sources.plan_feed.current import (
    PIPELINE,
    SILVER,
    bronze,
    latest_batch,
    newest_plans,
    news_for_silver,
    scope,
)
from src.sources.plan_feed.schema import AGES
from src.utils import spark as spark_utils
from src.utils.merge import replace_partitions
from src.utils.refusal import start
from src.utils.run_log import job_run, record_rejected, set_watermark

log = logging.getLogger(__name__)
TABLE = "plan_pricing_detailed"
STILL_SOLD = "9999-12-30"  # a day on which only the current rows are valid


def with_moment(plans: DataFrame) -> DataFrame:
    """Adds the day whose prices and addresses count for each plan."""
    last_day = F.date_sub("available_to", 1)
    return plans.withColumn("_moment", F.coalesce(last_day, F.lit(STILL_SOLD).cast("date")).cast("timestamp"))


def valid_then(rows: DataFrame) -> DataFrame:
    """Keeps the version of each row that was the current one at `_moment`."""
    return rows.where("_valid_from <= _moment AND _moment < _valid_to")


def usable_prices(pricings: DataFrame, plans: DataFrame) -> DataFrame:
    """Today's prices, and for withdrawn plans the last prices they had. Also those of plans we don't know."""
    moments = with_moment(plans).select("year", F.col("id").alias("plan_id"), "_moment")
    today = F.lit(STILL_SOLD).cast("timestamp")
    return valid_then(
        pricings.join(F.broadcast(moments), ["year", "plan_id"], "left").withColumn(
            "_moment", F.coalesce("_moment", today)
        )
    )


def build_prices(
    plans: DataFrame, pricings: DataFrame, zips: DataFrame, sold_in: DataFrame, counties: DataFrame
) -> DataFrame:
    """`pricings` comes from usable_prices. `zips` and `sold_in` hold every version, also the closed ones."""
    pairs = ", ".join(f"{age}, age_{age}, age_{age}_tobacco" for age in AGES)
    plans = with_moment(plans)
    # Nearly every plan has the same moment, today. Withdrawn ones add a few more.
    moments = F.broadcast(plans.select("year", "_moment").distinct())
    addresses = (
        valid_then(zips.join(moments, "year"))
        .select("year", "_moment", "rating_area_id", "county_id", "zip_code_id")
        .join(
            valid_then(sold_in.join(moments, "year")).select(
                "year", "_moment", "service_area_id", "county_id", "zip_code_id"
            ),
            ["year", "_moment", "county_id", "zip_code_id"],
        )
        .join(
            F.broadcast(
                counties.select("year", F.col("id").alias("county_id"), F.col("name").alias("county_name"))
            ),
            ["year", "county_id"],
            "left",  # a county missing from the vendor's list keeps its prices, only without a name
        )
    )
    return (
        F.broadcast(plans.select("year", "_moment", "state", F.col("id").alias("plan_id"), "service_area_id"))
        .join(pricings.drop("state", "_moment"), ["year", "plan_id"])
        .join(addresses, ["year", "_moment", "service_area_id", "rating_area_id"])
        .select(
            F.col("year").alias("plan_year"),
            F.col("state").alias("state_code"),
            F.col("zip_code_id").alias("zip_code"),
            F.col("county_id").alias("fips_code"),
            "county_name",
            "plan_id",
            F.concat_ws("-", F.substring("rating_area_id", 1, 2), F.substring("rating_area_id", 3, 2)).alias("rating_area_id"),
            F.expr(f"stack({len(AGES)}, {pairs}) AS (age, base_premium, tobacco_premium)"),
        )
        .withColumn("base_premium", F.col("base_premium").cast("decimal(10,2)"))
        .withColumn("tobacco_premium", F.col("tobacco_premium").cast("decimal(10,2)"))
        .where("base_premium > 0")
    )  # fmt: skip


def run(spark: SparkSession) -> int:
    with job_run(PIPELINE, "silver", TABLE, "job_silver_plan_pricing") as counts:
        states = news_for_silver(spark, TABLE)
        if not states:
            counts.skipped = True
            return 0
        files = SILVER[TABLE]
        batch, area = latest_batch(spark, files), scope(spark, states)
        plans = newest_plans(spark, states).cache()
        mine = {n: bronze(spark, n).join(area, ["state", "year"], "left_semi") for n in files if n != "plans"}
        prices = usable_prices(mine["pricings"], plans).cache()
        unknown = prices.join(
            plans.select("year", F.col("id").alias("plan_id")), ["year", "plan_id"], "left_anti"
        ).cache()
        if count := unknown.count():
            example = unknown.select("plan_id", "year").first()
            record_rejected(
                PIPELINE,
                TABLE,
                "price for a plan that is not in the plans file",
                count,
                str(example and example.asDict()),
            )
            counts.rejected = count
        counts.read = prices.count()
        counties = mine["counties"].where("_is_active")
        rows = build_prices(
            plans, prices, mine["zip_counties"], mine["service_area_zip_counties"], counties
        ).withColumn("_updated_at", F.current_timestamp())
        counts.inserted = replace_partitions(
            spark,
            f"silver.{TABLE}",
            rows,
            ["plan_year", "state_code"],
            ["zip_code", "fips_code", "age", "plan_id"],
        )
        set_watermark(PIPELINE, "silver", TABLE, batch)
        return counts.inserted


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    spark = spark_utils.session("silver_plan_pricing")
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lakehouse.silver")
    changed = run(spark)
    spark.stop()
    spark_utils.report(changed)


if __name__ == "__main__":
    start(main)
