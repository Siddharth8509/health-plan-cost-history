"""bronze.cdc_plans -> silver.plan_benefit_design: one row per plan, year, benefit and network.

The vendor writes 40 benefits as free text. benefit_text.py turns each text into numbers.
"""

from __future__ import annotations

import argparse
import logging
from dataclasses import astuple

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from src.sources.plan_feed.benefit_text import parse_share, split_networks, visit_limit
from src.sources.plan_feed.current import PIPELINE, SILVER, latest_batch, newest_plans, news_for_silver, scope
from src.sources.plan_feed.schema import BENEFIT_COLUMNS
from src.utils import spark as spark_utils
from src.utils.merge import sync
from src.utils.refusal import start
from src.utils.run_log import job_run, record_rejected, set_watermark

log = logging.getLogger(__name__)
TABLE = "plan_benefit_design"
PARSED = (
    "raw_benefit_text string, is_in_network boolean, raw_text string, visit_limit int, share_type string, "
    "is_covered boolean, is_not_applicable boolean, copay_before_deduct double, copay_after_deduct double, "
    "coinsurance double, first_visits int, first_visits_copay double"
)


def parse_texts(texts: list[str]) -> list[tuple]:
    """Two rows per text: inside and outside the plan's network."""
    rows = []
    for text in texts:
        limit = visit_limit(text)
        for in_network, part in zip((True, False), split_networks(text), strict=True):
            rows.append((text, in_network, part, limit, *astuple(parse_share(part))))
    return rows


def build_benefits(vendor: DataFrame) -> DataFrame:
    pairs = ", ".join(f"'{c}', `{c}`" for c in BENEFIT_COLUMNS)
    long = vendor.select(
        F.col("id").alias("plan_id"),
        F.col("year").alias("plan_year"),
        F.col("state").alias("state_code"),
        F.expr(f"stack({len(BENEFIT_COLUMNS)}, {pairs}) AS (benefit_name, raw_benefit_text)"),
    ).withColumn("raw_benefit_text", F.coalesce("raw_benefit_text", F.lit("")))
    texts = [r[0] for r in long.select("raw_benefit_text").distinct().collect()]
    log.info("%d different benefit texts", len(texts))
    parsed = vendor.sparkSession.createDataFrame(parse_texts(texts), PARSED)
    return long.join(F.broadcast(parsed), "raw_benefit_text").drop("raw_benefit_text")


def run(spark: SparkSession) -> int:
    with job_run(PIPELINE, "silver", TABLE, "job_silver_benefit_design") as counts:
        states = news_for_silver(spark, TABLE)
        if not states:
            counts.skipped = True
            return 0
        batch = latest_batch(spark, SILVER[TABLE])
        benefits = build_benefits(newest_plans(spark, states)).cache()
        counts.read = benefits.count()
        unclear = benefits.where("is_not_applicable AND is_in_network").cache()
        if count := unclear.count():
            # The row stays, marked, because the benefit exists. Only its cost is unknown.
            example = unclear.select("raw_text").collect()[0][0]
            record_rejected(PIPELINE, TABLE, "text not understood", count, example)
            counts.rejected = count
        business = benefits.columns
        rows = benefits.withColumn("_updated_at", F.current_timestamp()).withColumn(
            "_airflow_run_id", spark_utils.run_id()
        )
        area = scope(spark, states).toDF("state_code", "plan_year")
        keys = ["plan_id", "plan_year", "benefit_name", "is_in_network"]
        changes = sync(spark, f"silver.{TABLE}", rows, keys, business, area)
        counts.inserted, counts.updated, counts.deleted = changes.inserted, changes.updated, changes.deleted
        set_watermark(PIPELINE, "silver", TABLE, batch)
        return changes.total


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    spark = spark_utils.session("silver_benefit_design")
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lakehouse.silver")
    changed = run(spark)
    spark.stop()
    spark_utils.report(changed)


if __name__ == "__main__":
    start(main)
