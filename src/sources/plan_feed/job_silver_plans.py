"""bronze.cdc_plans -> silver.dim_plans: one row per plan and year, with real types and numbers."""

from __future__ import annotations

import argparse
import logging

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F

from src.sources.plan_feed.benefit_text import is_shared_with_medical, parse_amount
from src.sources.plan_feed.current import PIPELINE, SILVER, latest_batch, newest_plans, news_for_silver, scope
from src.sources.plan_feed.schema import CHILD_ONLY, FLAGS, MEDICAL_LIMITS, METAL_LEVELS, RATINGS
from src.utils import spark as spark_utils
from src.utils.merge import sync
from src.utils.refusal import start
from src.utils.run_log import job_run, record_rejected, set_watermark

log = logging.getLogger(__name__)
TABLE = "dim_plans"
DRUG_LIMITS = {
    "drug_deductible_individual": "individual_drug_deductible",
    "drug_deductible_family": "family_drug_deductible",
    "drug_maximum_out_of_pocket_individual": "individual_drug_moop",
    "drug_maximum_out_of_pocket_family": "family_drug_moop",
}


def limits(plans: DataFrame) -> DataFrame:
    """Reads every different text once, in Python, and joins the amounts back."""
    result = plans
    for number, text in {**MEDICAL_LIMITS, **DRUG_LIMITS}.items():
        texts = [r[0] for r in plans.select(text).where(F.col(text).isNotNull()).distinct().collect()]
        amounts = plans.sparkSession.createDataFrame(
            [(t, parse_amount(t), is_shared_with_medical(t)) for t in texts],
            f"{text} string, {number} double, `{number}_shared` boolean",
        )
        result = result.join(F.broadcast(amounts), text, "left")
    return result


def flag(column: str) -> Column:
    return F.lower(F.col(column)).cast("boolean").alias(column)


def build_plans(vendor: DataFrame) -> DataFrame:
    metal = F.create_map(*(F.lit(x) for pair in METAL_LEVELS.items() for x in pair))
    # A plan with no word about drug limits is treated as sharing the medical ones, and marked.
    assumed = F.coalesce(*(F.col(f"`{c}_shared`") for c in DRUG_LIMITS)).isNull()
    return limits(vendor).select(
        F.col("id").alias("plan_id"),
        F.col("year").alias("plan_year"),
        F.col("state").alias("state_code"),
        metal[F.col("level")].alias("metal_level"),
        F.col("carrier_name").alias("issuer_name"),
        F.coalesce("hios_issuer_id", F.substring("id", 1, 5)).alias("hios_issuer_id"),
        F.coalesce("display_name", "name").alias("plan_marketing_name"),
        "plan_type",
        "network_name",
        F.col("network_size").cast("int").alias("network_size"),
        "service_area_id",
        *(F.col(c) for c in MEDICAL_LIMITS),
        *(F.col(c) for c in DRUG_LIMITS),
        assumed.alias("drug_limits_assumed"),
        F.coalesce(F.col("coinsurance").cast("double"), F.lit(0.0)).alias("coinsurance"),
        F.col("actuarial_value").cast("double").alias("actuarial_value"),
        (F.col("embedded_deductible") == "embedded").alias("embedded_deductible"),
        *(flag(c) for c in FLAGS),
        F.coalesce(~F.lower("child_dental").contains("in-network: not covered"), F.lit(False)).alias("child_dental"),
        F.col("plan_market").alias("plan_market_var"),
        F.coalesce("benefits_summary_url", "summary_of_benefits_url").alias("sbc_url"),
        "drug_formulary_url",
        "network_provider_directory_url",
        "logo_url",
        "customer_service_phone_number",
        *(F.col(c).cast("int").alias(c.replace("cms_quality_ratings_", "quality_")) for c in RATINGS),
        F.col("effective_date").cast("date").alias("effective_date"),
        F.col("expiration_date").cast("date").alias("expiration_date"),
        # When the vendor last said something about this plan. Withdrawing it counts too.
        F.greatest(F.col("updated_at").cast("timestamp"), F.col("available_to").cast("timestamp")).alias("vendor_updated_at"),
        "available_from",
        "available_to",
    )  # fmt: skip


def refuse(plans: DataFrame) -> tuple[DataFrame, int]:
    """Plans we can't use: without limits, or only for children (their price is the child price at every age)."""
    required = [F.col(c).isNull() for c in MEDICAL_LIMITS] + [F.col("metal_level").isNull()]
    unusable = F.coalesce(*(F.when(r, F.lit("no metal level or yearly limit")) for r in required))
    marked = plans.withColumn("_refused", unusable).cache()
    refused = marked.where("_refused IS NOT NULL")
    count = refused.count()
    if count:
        example = refused.select("plan_id", "plan_year").first()
        record_rejected(
            PIPELINE, TABLE, "no metal level or yearly limit", count, str(example and example.asDict())
        )
    return marked.where("_refused IS NULL").drop("_refused"), count


def run(spark: SparkSession) -> int:
    with job_run(PIPELINE, "silver", TABLE, "job_silver_plans") as counts:
        states = news_for_silver(spark, TABLE)
        if not states:
            counts.skipped = True
            return 0
        batch = latest_batch(spark, SILVER[TABLE])
        vendor = (
            newest_plans(spark, states)
            .where(F.coalesce(F.lower("covered_ages"), F.lit("")) != CHILD_ONLY)
            .cache()
        )
        plans, counts.rejected = refuse(build_plans(vendor))
        counts.read = vendor.count()
        assumed = plans.where("drug_limits_assumed").count()
        if assumed:
            counts.message = f"{assumed} plans without drug limits are treated as sharing the medical limits"
        business = plans.columns
        rows = plans.withColumn("_updated_at", F.current_timestamp()).withColumn(
            "_airflow_run_id", spark_utils.run_id()
        )
        area = scope(spark, states).toDF("state_code", "plan_year")
        changes = sync(spark, f"silver.{TABLE}", rows, ["plan_id", "plan_year"], business, area)
        counts.inserted, counts.updated, counts.deleted = changes.inserted, changes.updated, changes.deleted
        set_watermark(PIPELINE, "silver", TABLE, batch)
        return changes.total


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    spark = spark_utils.session("silver_plans")
    spark.sql("CREATE NAMESPACE IF NOT EXISTS lakehouse.silver")
    changed = run(spark)
    spark.stop()
    spark_utils.report(changed)


if __name__ == "__main__":
    start(main)
