"""Did a vendor delivery make plans disappear? Runs on the cleaned plans, before anything in gold is written.

Compares the number of plans on sale per state and year with the last time this check passed. Losing a few plans is
normal. Losing more than 30% means that a file was cut off or a filter broke. Every plan on sale needs a price too.

This is the gate between silver and gold. What it lets through is remembered as a batch number, and the gold jobs take
nothing newer than that (see `checked_batch`).
"""

from __future__ import annotations

import argparse
import logging
from typing import Any

from pyspark.sql import SparkSession
from pyspark.sql import functions as F

from src.sources.plan_feed.current import CHECK, PIPELINE, bronze, silver_is_complete
from src.sources.plan_feed.delivery import LARGEST_LOSS, TOOL, accepted_loss, use_acceptance
from src.utils import settings
from src.utils import spark as spark_utils
from src.utils.postgres import query
from src.utils.refusal import start
from src.utils.run_log import get_watermark, job_run, record_check, set_watermark

log = logging.getLogger(__name__)


def shrunk(before: dict[str, int], now: dict[str, int]) -> dict[str, str]:
    """States and years that lost too many plans, for example {"AZ 2026": "150 -> 12"}."""
    return {
        key: f"{count} -> {now.get(key, 0)}"
        for key, count in before.items()
        if now.get(key, 0) < count * (1 - LARGEST_LOSS)
    }


def last_good_counts() -> dict[str, int]:
    rows = query(
        settings.ops_db(),
        """SELECT details -> 'counts' FROM ops.data_check
           WHERE check_name = %s AND passed ORDER BY checked_at DESC LIMIT 1""",
        (CHECK,),
    )
    return rows[0][0] if rows else {}


def last_deliveries(spark: SparkSession) -> dict[str, tuple[str, str, int]]:
    """The day of the last delivery per state and year: a person accepts a loss for one delivery."""
    days = bronze(spark, "plans").groupBy("state", "year").agg(F.max(F.to_date("_valid_from")).alias("day"))
    return {f"{r['state']} {r['year']}": (str(r["day"]), r["state"], r["year"]) for r in days.collect()}


def plans_on_sale(spark: SparkSession) -> tuple[dict[str, int], int]:
    """How many plans are on sale per state and year, and how many of all those have no price anywhere."""
    on_sale = spark.table("lakehouse.silver.dim_plans").where("available_to IS NULL")
    prices = spark.table("lakehouse.silver.plan_pricing_detailed").select("plan_id", "plan_year").distinct()
    key = F.concat_ws(" ", "state_code", "plan_year").alias("key")
    counts = {r["key"]: r["count"] for r in on_sale.groupBy(key).count().collect()}
    return counts, on_sale.join(prices, ["plan_id", "plan_year"], "left_anti").count()


def run(spark: SparkSession) -> None:
    with job_run(PIPELINE, "check", CHECK, "job_check_plan_counts") as counts:
        batch = silver_is_complete(spark)
        now, unpriced = plans_on_sale(spark)
        days = last_deliveries(spark)
        lost, accepted = shrunk(last_good_counts(), now), {}
        for key in list(lost):
            if key in days and (by := accepted_loss(*days[key])):
                accepted[key] = {"plans": lost.pop(key), **by}
        counts.read = sum(now.values())
        failed = len(lost) + unpriced
        details: dict[str, Any] = {"counts": now, "lost": lost, "unpriced": unpriced, "accepted": accepted}
        record_check(CHECK, "dim_plans", len(now), failed, details=details)
        if failed:
            hint = f' If this is right: {TOOL} --stored <day> --accept-loss-by "<name>"' if lost else ""
            raise RuntimeError(
                f"Too few plans: {lost or ''} {f'{unpriced} plans have no price' if unpriced else ''}.{hint}"
            )
        for delivery in days.values():
            use_acceptance(*delivery)
        if batch > get_watermark(PIPELINE, "check", CHECK):
            set_watermark(PIPELINE, "check", CHECK, batch)


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    spark = spark_utils.session("check_plan_counts")
    run(spark)
    spark.stop()
    spark_utils.report(0)


if __name__ == "__main__":
    start(main)
