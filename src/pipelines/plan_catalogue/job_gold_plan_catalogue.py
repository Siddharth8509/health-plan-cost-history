"""silver plans, benefits and prices -> the three gold tables that a plan search needs.

    gold.medical_plans                 one row per plan and year
    gold.plan_benefits_standardized    how good is its coverage, compared with other plans in the state?
    gold.plan_pricing_zip              what does it cost at this address and age?

Only states and years with a new vendor delivery are rebuilt, and only if that delivery passed the check on the number of
plans. After a change in score.csv, every plan gets a new score. This job runs last, after the expected cost, so a plan
that is on sale here has everything a comparison needs.
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Callable, Sequence
from pathlib import Path

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.window import Window

from src.pipelines.plan_catalogue.score import SCORE_FILE, Score, read_score
from src.sources.plan_feed.current import PIPELINE, SILVER, checked_batch, scope, states_with_news
from src.utils import settings_file
from src.utils import spark as spark_utils
from src.utils.merge import replace_partitions, sync
from src.utils.refusal import start
from src.utils.run_log import get_watermark, job_run, set_watermark

log = logging.getLogger(__name__)
JOB = "job_gold_plan_catalogue"
STATE_YEAR = ("state_code", "plan_year")

SCORE_STATE = "coverage_score_settings"  # the name of the note in ops.platform_state
BENEFIT_OF = {
    "pcp": "primary_care_physician", "specialist": "specialist", "emergency": "emergency_room",
    "rx1": "generic_drugs", "rx2": "preferred_brand_drugs", "rx3": "non_preferred_brand_drugs",
}  # fmt: skip


def medical_plans(silver_plans: DataFrame) -> DataFrame:
    renamed = {"plan_marketing_name": "plan_name", "plan_type": "network_type"}
    left_out = {"service_area_id", "actively_marketed"}
    return silver_plans.select(
        *(
            F.col(c).alias(renamed.get(c, c))
            for c in silver_plans.columns
            if c not in left_out and not c.startswith("_")
        ),
        F.col("available_to").isNull().alias("is_available"),
    )


def compared_with_state(value: Column, counts: Column) -> Column:
    """How many standard deviations from the average plan. Withdrawn plans get a score but don't set the average."""
    group = Window.partitionBy(*STATE_YEAR)
    average = F.avg(F.when(counts, value)).over(group)
    spread = F.stddev(F.when(counts, value)).over(group)
    return F.when(spread.isNull() | (spread == 0), F.lit(0.0)).otherwise((value - average) / spread)


def standardized_benefits(silver_plans: DataFrame, benefit_design: DataFrame, score: Score) -> DataFrame:
    copays = (
        benefit_design.where("is_in_network")
        .groupBy("plan_id", "plan_year")
        .agg(
            *(F.max(F.when(F.col("benefit_name") == benefit, F.coalesce("first_visits_copay", "copay_before_deduct"))).alias(name)
              for name, benefit in BENEFIT_OF.items()),
            *(F.max(F.when(F.col("benefit_name") == benefit, F.col("raw_text"))).alias(f"{name}_raw_text")
              for name, benefit in BENEFIT_OF.items()),
        )
    )  # fmt: skip
    plans = silver_plans.select(
        "plan_id", *STATE_YEAR, F.col("plan_type").alias("network_type"),
        F.col("medical_deductible_individual").alias("deductible"),
        F.col("medical_maximum_out_of_pocket_individual").alias("max_out_of_pocket"),
        F.col("available_to").isNull().alias("_counts"),
    ).join(copays, ["plan_id", "plan_year"])  # fmt: skip
    network = F.create_map(*(F.lit(x) for pair in score.networks.items() for x in pair))
    features = {
        "network": F.coalesce(network[F.col("network_type")], F.lit(0.0)),
        "deductible": F.col("deductible"),
        "max_out_of_pocket": F.col("max_out_of_pocket"),
        **{name: F.coalesce(F.col(name), F.lit(price)) for name, price in score.full_prices.items()},
    }
    for name, value in features.items():
        plans = plans.withColumn(f"{name}_stand", compared_with_state(value, F.col("_counts")))
    leanness = sum((F.col(f"{n}_stand") * w for n, w in score.weights.items()), F.lit(0.0))
    return (
        plans.withColumn("_leanness", leanness)
        # Turned around, so that a higher score means better coverage.
        .withColumn("coverage_score", F.round(-compared_with_state(F.col("_leanness"), F.col("_counts")), 6))
        .drop("_leanness", "_counts")
    )


def pricing_by_zip(silver_prices: DataFrame, silver_plans: DataFrame) -> DataFrame:
    """The prices of the plans that we know. A plan that silver refused has none."""
    known = F.broadcast(silver_plans.select("plan_id", "plan_year"))
    return (
        silver_prices.join(known, ["plan_id", "plan_year"], "left_semi")
        .withColumnRenamed("rating_area_id", "rating_area")
        .drop("_updated_at")
    )


def rebuild(
    spark: SparkSession,
    table: str,
    files: Sequence[str],
    build: Callable[[DataFrame], DataFrame],
    large: bool = False,
    made_with: tuple[str, Path] | None = None,
) -> int:
    """`build` gets the states and years with news and returns the rows they should have. `made_with` is a file with numbers
    for the calculation, and the name under which we remember it. When it has changed, every state and year is news."""
    with job_run(PIPELINE, "gold", table, JOB) as counts:
        checked, after = checked_batch(), get_watermark(PIPELINE, "gold", table)
        if made_with and settings_file.has_changed(*made_with):
            if after:
                counts.message = f"{made_with[1].name} changed, so every plan is calculated again"
            after = 0
        states = states_with_news(spark, files, after=after, up_to=checked)
        if not states:
            counts.skipped = True
            return 0
        area = scope(spark, states).toDF(*STATE_YEAR)
        rows = build(area)
        if large:
            stamped = rows.withColumn("_updated_at", F.current_timestamp())
            order = ["zip_code", "fips_code", "age", "plan_id"]
            counts.read = counts.inserted = replace_partitions(
                spark, f"gold.{table}", stamped, ["plan_year", "state_code"], order
            )
        else:
            compare = rows.columns
            stamped = rows.withColumn("_updated_at", F.current_timestamp()).withColumn(
                "_airflow_run_id", spark_utils.run_id()
            )
            changes = sync(spark, f"gold.{table}", stamped, ["plan_id", "plan_year"], compare, area)
            counts.inserted, counts.updated, counts.deleted = (
                changes.inserted,
                changes.updated,
                changes.deleted,
            )
            counts.read = rows.count()
        set_watermark(PIPELINE, "gold", table, checked)
        if made_with:
            settings_file.remember(*made_with)
        return counts.changed


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    spark = spark_utils.session("gold_plan_catalogue")
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lakehouse.gold")

    def silver(name: str, area: DataFrame) -> DataFrame:
        return spark.table(f"lakehouse.silver.{name}").join(area, list(STATE_YEAR), "left_semi")

    changed = rebuild(spark, "medical_plans", ["plans"], lambda a: medical_plans(silver("dim_plans", a)))
    changed += rebuild(
        spark, "plan_benefits_standardized", ["plans"],
        lambda a: standardized_benefits(silver("dim_plans", a), silver("plan_benefit_design", a), read_score()),
        made_with=(SCORE_STATE, SCORE_FILE),
    )  # fmt: skip
    changed += rebuild(
        spark, "plan_pricing_zip", SILVER["plan_pricing_detailed"],
        lambda a: pricing_by_zip(silver("plan_pricing_detailed", a), silver("dim_plans", a)), large=True,
    )  # fmt: skip
    spark.stop()
    spark_utils.report(changed)


if __name__ == "__main__":
    start(main)
