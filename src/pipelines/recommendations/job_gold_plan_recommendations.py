"""gold HR tables + gold plan tables -> gold.plan_recommendations: five plans per enrollment.

An open enrollment is calculated again on every run. A decided one is frozen: its list stays as it was on the day of the
choice, even if prices change later. Without that, a correction could make it look as if somebody ignored our advice.
Time passes without any change in the data too: windows close. So this job has to run every day.
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timedelta, timezone

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from src.pipelines.recommendations.losses import HOW_TO_ACCEPT, accepted_shares, is_too_much
from src.pipelines.recommendations.ranking import (
    PERIOD,
    enrollments,
    household_members,
    offers,
    rank_offers,
    read_weights,
    unreadable_dates,
)
from src.sources.plan_feed.current import COSTS, gold_behind
from src.utils import spark as spark_utils
from src.utils.merge import sync
from src.utils.refusal import RefusedError, start
from src.utils.run_log import get_state, job_run, record_rejected, set_state

log = logging.getLogger(__name__)
TABLE = "plan_recommendations"
REPORTED = "enrollments_without_new_list"  # the name of the note in ops.platform_state
NO_PLAN = "no plan is sold at this address"
NO_DATE = {
    "effective_from": "the planned start is not written like 2026-10-01 (effective_from)",
    "onboarding_until": "the last day to choose is not written like 2026-10-01 (onboarding_until)",
    "date_of_birth": "a birth date is not written like 2026-10-01 (date_of_birth)",
}


def split_work(
    enrolled: DataFrame, known: DataFrame | None, now: datetime
) -> tuple[DataFrame, DataFrame | None]:
    """Which enrollments to calculate, and which existing lists only have to be frozen.

    A frozen list is only calculated again if the enrollment really is open again, for example because HR gave
    somebody more time. `now` is the real moment: an `--as-of` in the past must not bring back an older list.
    """
    if known is None:
        return enrolled, None
    lists = known.groupBy(PERIOD).agg(F.min("is_frozen").alias("_list_is_frozen"))
    state = enrolled.join(lists, PERIOD, "left").cache()
    open_again = F.col("decided_at") > F.lit(now).cast("timestamp")
    to_calculate = state.where(
        F.col("_list_is_frozen").isNull() | (~F.col("is_frozen") & (~F.col("_list_is_frozen") | open_again))
    ).drop("_list_is_frozen")
    to_freeze = state.where("is_frozen AND NOT _list_is_frozen").select(PERIOD, "decided_at", "choice_date")
    return to_calculate, to_freeze


def removed(enrolled: DataFrame, known: DataFrame) -> DataFrame:
    """Lists of enrollments that HR deleted, or changed into another kind. Stops if a plan year loses too many of them."""

    def per_year(rows: DataFrame) -> dict[int, int]:
        return {r["plan_year"]: r["count"] for r in rows.groupBy("plan_year").count().collect()}

    before = known.select(PERIOD, "plan_year").distinct().cache()
    gone = before.join(enrolled.select(PERIOD), PERIOD, "left_anti").cache()
    total, lost = per_year(before), per_year(gone)
    too_much = [year for year in sorted(lost) if is_too_much(total[year], total[year] - lost[year])]
    accepted = accepted_shares(too_much)
    if problems := [
        f"plan year {year}: {lost[year]} of {total[year]} enrollments with a list are gone"
        for year in too_much
        if total[year] - lost[year] < total[year] * accepted.get(year, 1)
    ]:
        raise RefusedError(f"{'; '.join(problems)}. Is gold.onboarding_period complete? {HOW_TO_ACCEPT}")
    return gone.select(PERIOD)


def report_new(problems: dict[str, str]) -> None:
    """Writes down for which enrollments we can't make a list, and why. Only what is new: this job runs every hour, and the
    same person every time would look like many, and set off the alert for refused records."""
    known = json.loads(get_state(REPORTED) or "{}")
    for reason in sorted(set(problems.values())):
        if new := sorted(p for p, why in problems.items() if why == reason and known.get(p) != why):
            record_rejected("recommendations", TABLE, reason, len(new), str({PERIOD: new[0]}))
    if problems != known:
        set_state(REPORTED, json.dumps(problems))


def run(spark: SparkSession, as_of: datetime) -> int:
    with job_run("recommendations", "gold", TABLE, "job_gold_plan_recommendations") as counts:
        if behind := gold_behind():
            counts.skipped = True
            counts.message = f"Waits for {', '.join(behind)}: {COSTS} is already from a newer delivery"
            return 0

        def gold(name: str) -> DataFrame:
            return spark.table(f"lakehouse.gold.{name}")

        now = F.lit(as_of).cast("timestamp")
        enrolled = enrollments(gold("onboarding_period"), gold("benefit"), gold("shopping_preference"), now)
        known = gold(TABLE) if spark_utils.table_exists(spark, f"gold.{TABLE}") else None
        to_calculate, to_freeze = split_work(enrolled, known, datetime.now(timezone.utc))
        to_calculate = to_calculate.cache()
        members = household_members(gold("insured"), to_calculate).cache()
        # Without its dates an enrollment can't be ranked. It is left out here, so it keeps the list that it has.
        unreadable = unreadable_dates(to_calculate, members).cache()
        readable = to_calculate.join(unreadable, PERIOD, "left_anti").cache()
        found = offers(
            readable, members, gold("plan_pricing_zip"), gold("medical_plans"), gold("expected_oop"),
            gold("plan_benefits_standardized"),
        )  # fmt: skip
        lists = rank_offers(found, read_weights()).cache()
        scope = readable.select(PERIOD)
        counts.read = to_calculate.count()
        nothing = readable.join(lists.select(PERIOD).distinct(), PERIOD, "left_anti").select(PERIOD)
        problems = {r[PERIOD]: NO_PLAN for r in nothing.collect()}
        problems |= {r[PERIOD]: NO_DATE[r["field"]] for r in unreadable.collect()}
        report_new(problems)
        counts.rejected = len(problems)
        wanted = lists
        if known is not None and to_freeze is not None:
            frozen = (
                known.drop("calculated_at", "_airflow_run_id", "decided_at", "choice_date")
                .join(to_freeze, PERIOD)
                .withColumn("is_frozen", F.lit(True))
            )
            wanted = lists.unionByName(frozen.select(*lists.columns))
            scope = scope.unionByName(to_freeze.select(PERIOD)).unionByName(removed(enrolled, known))
        compare = [c for c in wanted.columns if c not in (PERIOD, "rank")]
        rows = wanted.withColumn("calculated_at", F.current_timestamp()).withColumn(
            "_airflow_run_id", spark_utils.run_id()
        )
        changes = sync(spark, f"gold.{TABLE}", rows, [PERIOD, "rank"], compare, scope)
        counts.inserted, counts.updated, counts.deleted = changes.inserted, changes.updated, changes.deleted
        return changes.total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", help="pretend that today is this day (used when history is replayed)")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    as_of = (
        datetime.fromisoformat(args.as_of).replace(tzinfo=timezone.utc) + timedelta(days=1)
        if args.as_of
        else now
    )
    spark = spark_utils.session("gold_plan_recommendations")
    changed = run(spark, min(as_of, now))
    spark.stop()
    spark_utils.report(changed)


if __name__ == "__main__":
    start(main)
