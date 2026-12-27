"""The five best plans for every enrollment, and why. The rules are explained in SPEC.md.

Only DataFrame in, DataFrame out: reading, writing and freezing is the job's work.
"""

from __future__ import annotations

import csv
from functools import reduce
from pathlib import Path

from pyspark.sql import Column, DataFrame
from pyspark.sql import functions as F
from pyspark.sql.window import Window

from src.utils.settings import BUSINESS_TIME_ZONE

WEIGHTS_FILE = Path(__file__).with_name("weights.csv")
PERIOD = "onboarding_period_id"
KEEP = 5
CARE_LEVELS = ("ESSENTIAL", "MODERATE", "ABOVE_AVERAGE", "EXTENSIVE")
MAX_HOUSEHOLD = 6
OLDEST_PRICED_AGE = 65
ADULT = 21  # from this age on everybody is charged, and tobacco may cost extra
CHILDREN_CHARGED = 3

# Measure -> (column, True if a low value is good, label when a plan leads on this measure only)
MEASURES: dict[str, tuple[str, bool, str]] = {
    "premium": ("monthly_premium_after_allowance", True, "Lowest premium"),
    "yearly_cost": ("expected_yearly_cost", True, "Lowest yearly cost"),
    "bad_year": ("bad_year_cost", True, "Safest in a bad year"),
    "coverage": ("coverage_score", False, "Best coverage"),
}
LEADS_ON_MORE = "Balanced fit"
GOOD_AT_ALL = "Strong all-rounder"
NOTHING_STANDS_OUT = "Among the five best"


def read_weights(path: Path = WEIGHTS_FILE) -> dict[str, dict[str, float]]:
    with path.open(encoding="utf-8") as f:
        weights = {row["risk_tolerance"]: {m: float(row[m]) for m in MEASURES} for row in csv.DictReader(f)}
    for tolerance, values in weights.items():
        if abs(sum(values.values()) - 1) > 1e-9 or min(values.values()) < 0:
            raise ValueError(f"weights.csv: the weights for {tolerance} must be positive and add up to 1")
    if set(weights) != {"LOW", "MEDIUM", "HIGH"}:
        raise ValueError("weights.csv needs exactly one line for LOW, MEDIUM and HIGH")
    return weights


def day(column: str) -> Column:
    """Dates are text in the HR database, so anything can be in there. Empty if it isn't a date such as 2026-10-01.

    A cast would stop the lists of everybody for one birth date like 04/12/1986, and read " 1986-04-12" as the first of April.
    """
    return F.try_to_date(F.substring(column, 1, 10), "yyyy-MM-dd")


def enrollments(periods: DataFrame, benefits: DataFrame, preferences: DataFrame, as_of: Column) -> DataFrame:
    """Every enrollment in which somebody chooses a plan, with the moment the choice was made."""
    submitted = (
        benefits.where("benefit_type = 'MAJOR_MEDICAL' AND submitted_at IS NOT NULL")
        .groupBy(F.col("period_id").alias(PERIOD))
        .agg(F.min("submitted_at").alias("submitted_at"))
    )
    tolerance = preferences.where("type = 'FINANCIAL_RISK_TOLERANCE'").select(
        PERIOD, F.col("value").alias("risk_tolerance")
    )
    last_day = day("onboarding_until")
    # The window closes at midnight after the last day, where the employers are. Every moment is kept in UTC.
    closes = F.to_utc_timestamp(F.date_add(last_day, 1).cast("timestamp"), BUSINESS_TIME_ZONE)
    chosen = F.least("submitted_at", "waived_at", as_of)
    # Coverage starts on the first of a month after the choice. The application moves a start that has passed in the
    # moment somebody decides, but never into the next year. Until then we do the same with the choice of today.
    planned, next_month = F.col("effective_from"), F.trunc(F.add_months("choice_date", 1), "month")
    last_start = F.make_date(F.year(planned), F.lit(12), F.lit(1))
    moved = F.greatest(planned, F.least(next_month, last_start))
    start = F.when(F.col("is_frozen") | planned.isNull(), planned).otherwise(moved)
    return (
        periods.where("type = 'SHOPPING'")
        .withColumnRenamed("id", PERIOD)
        .join(submitted, PERIOD, "left")
        .join(tolerance, PERIOD, "left")
        # The list stops changing when the employee submits or waives, or when the window closes.
        .withColumn("decided_at", F.least("submitted_at", "waived_at", closes))
        .select(
            PERIOD, "employee_id", "employer_id",
            F.year(day("effective_from")).alias("plan_year"),  # the start never leaves this year
            day("effective_from").alias("effective_from"),
            F.coalesce("allowance", F.lit(0)).alias("allowance"),
            F.coalesce("risk_tolerance", F.lit("MEDIUM")).alias("risk_tolerance"),
            "decided_at",
            F.coalesce(F.col("decided_at") <= as_of, F.lit(False)).alias("is_frozen"),
            # Which plans could be chosen: those on sale on the day of the decision, or today. A moment is a day where
            # the employers are, and after the last day of the window there was nothing left to choose.
            F.least(F.to_date(F.from_utc_timestamp(chosen, BUSINESS_TIME_ZONE)), last_day).alias("choice_date"),
        )
        .withColumn("effective_from", start)
    )  # fmt: skip


def household_members(insured: DataFrame, enrolled: DataFrame) -> DataFrame:
    """Everybody in the household, with age and care level. No age if a date can't be read."""
    age = F.floor(F.months_between("effective_from", day("date_of_birth")) / 12)
    priced_age = F.least(F.greatest(age, F.lit(0)), F.lit(OLDEST_PRICED_AGE)).cast("int")
    return insured.withColumnRenamed("period_id", PERIOD).join(
        enrolled.select(PERIOD, "effective_from"), PERIOD
    ).select(
        PERIOD, F.col("id").alias("insured_id"), F.col("type").alias("member_type"), "state", "zip_code", "fips_code",
        F.when(age.isNotNull(), priced_age).alias("age"),
        F.coalesce("anticipated_care_level", F.lit("MODERATE")).alias("care_level"),
        F.coalesce("is_smoker", F.lit(False)).alias("is_smoker"),
    )  # fmt: skip


def unreadable_dates(enrolled: DataFrame, members: DataFrame) -> DataFrame:
    """The enrollments for which a date is missing that we need, and in which field.

    The end of the window only matters as long as nobody has decided: without it we can't say until when that is possible.
    """
    ageless = members.where("age IS NULL").select(PERIOD).distinct().withColumn("_ageless", F.lit(True))
    field = (
        F.when(F.col("effective_from").isNull(), "effective_from")
        .when(F.col("decided_at").isNull(), "onboarding_until")
        .when(F.col("_ageless"), "date_of_birth")
    )
    return (
        enrolled.join(ageless, PERIOD, "left").select(PERIOD, field.alias("field")).where("field IS NOT NULL")
    )


def households(members: DataFrame) -> DataFrame:
    """One row per enrollment: address, oldest age, and how many people need each care level."""
    level = F.array_position(F.array(*map(F.lit, CARE_LEVELS)), F.col("care_level"))
    # Costs are known for up to six people. In a larger household the six who need most care count.
    neediest = Window.partitionBy(PERIOD).orderBy(level.desc(), "insured_id")
    counted = members.withColumn("_level", level).withColumn("_n", F.row_number().over(neediest))
    is_employee = F.col("member_type") == "EMPLOYEE"
    return counted.groupBy(PERIOD).agg(
        *(F.max(F.when(is_employee, F.col(c))).alias(c) for c in ("state", "zip_code", "fips_code")),
        F.max("age").alias("oldest_age"),
        *(
            F.count_if((F.col("_level") == i) & (F.col("_n") <= MAX_HOUSEHOLD))
            .cast("int")
            .alias(f"care_level_{i}_count")
            for i in range(1, len(CARE_LEVELS) + 1)
        ),
    )


def paying_ages(members: DataFrame) -> DataFrame:
    """Who is charged, and who at the tobacco price. Of the children under 21 only the three oldest are charged.

    Both are federal rules. A parent under 21 is no child, and is always charged.
    """
    is_child = (F.col("member_type") == "CHILD_OR_OTHER_DEPENDENT") & (F.col("age") < ADULT)
    child_number = F.row_number().over(
        Window.partitionBy(PERIOD, "_is_child").orderBy(F.desc("age"), "insured_id")
    )
    return (
        members.withColumn("_is_child", is_child)
        .withColumn("_n", child_number)
        .where(~F.col("_is_child") | (F.col("_n") <= CHILDREN_CHARGED))
        .withColumn("pays_tobacco", F.col("is_smoker") & (F.col("age") >= ADULT))
        .groupBy(PERIOD, "age", "pays_tobacco")
        .agg(F.count("*").alias("people"))
    )


def offers(
    enrolled: DataFrame,
    members: DataFrame,
    prices: DataFrame,
    plans: DataFrame,
    costs: DataFrame,
    coverage: DataFrame,
) -> DataFrame:
    """Every plan each household can buy, with the four measures."""
    house = households(members)
    paying = paying_ages(members)
    charged = paying.groupBy(PERIOD).agg(F.sum("people").alias("_charged"))
    asked = paying.join(
        house.select(PERIOD, "zip_code", "fips_code", F.col("state").alias("state_code")), PERIOD
    ).join(enrolled.select(PERIOD, "plan_year"), PERIOD)
    address = ["plan_year", "state_code", "zip_code", "fips_code", "age"]
    # An insurer without a tobacco price asks everybody the same.
    tobacco = F.when(F.col("pays_tobacco") & (F.col("tobacco_premium") > 0), F.col("tobacco_premium"))
    price = F.coalesce(tobacco, F.col("base_premium"))
    premiums = (
        prices.select(*address, "plan_id", "base_premium", "tobacco_premium")
        .join(F.broadcast(asked), address)
        .groupBy(PERIOD, "plan_id", "plan_year")
        .agg(
            F.sum(price * F.col("people")).cast("decimal(12,2)").alias("monthly_premium"),
            F.sum("people").alias("_priced"),
        )
        # Without a price for everybody the plan would look cheaper than it is.
        .join(F.broadcast(charged), PERIOD)
        .where("_priced = _charged")
        .drop("_priced", "_charged")
    )
    care = [f"care_level_{i}_count" for i in range(1, len(CARE_LEVELS) + 1)]
    catalogue = plans.select("plan_id", "plan_year", "metal_level", "available_from", "available_to")
    return (
        premiums.join(F.broadcast(enrolled), [PERIOD, "plan_year"])
        .join(F.broadcast(house.drop("state", "zip_code", "fips_code")), PERIOD)
        .join(F.broadcast(catalogue), ["plan_id", "plan_year"])
        .where("available_from <= choice_date AND (available_to IS NULL OR available_to > choice_date)")
        .where("metal_level <> 'Catastrophic' OR oldest_age < 30")  # by law only for people under 30
        .join(costs.select("plan_id", "plan_year", *care, "medical_expenses", "risk"), ["plan_id", "plan_year", *care])
        .join(F.broadcast(coverage.select("plan_id", "plan_year", "coverage_score")), ["plan_id", "plan_year"])
        .withColumn("monthly_premium_after_allowance", F.greatest(F.col("monthly_premium") - F.col("allowance"), F.lit(0)).cast("decimal(12,2)"))
        .withColumn("expected_yearly_cost", (F.col("monthly_premium_after_allowance") * 12 + F.col("medical_expenses")).cast("decimal(12,2)"))
        .withColumn("bad_year_cost", (F.col("expected_yearly_cost") + F.col("risk")).cast("decimal(12,2)"))
    )  # fmt: skip


def rank_offers(all_offers: DataFrame, weights: dict[str, dict[str, float]]) -> DataFrame:
    """Scores every offer against the others for the same household, and keeps the best five."""
    of_period = Window.partitionBy(PERIOD)
    scored = all_offers.withColumn("plans_compared", F.count("*").over(of_period).cast("int"))
    for name, (column, low_is_good, _) in MEASURES.items():
        order = of_period.orderBy(F.asc(column) if low_is_good else F.desc(column))
        scored = (
            scored.withColumn(f"{name}_points", F.round(1 - F.percent_rank().over(order), 6))  # 1 is best, 0 is worst
            .withColumn(f"_leads_{name}", F.rank().over(order) == 1)
        )  # fmt: skip

    def weighted(values: dict[str, float]) -> Column:
        return reduce(lambda a, b: a + b, (F.col(f"{m}_points") * w for m, w in values.items()))

    total = F.coalesce(*(F.when(F.col("risk_tolerance") == t, weighted(w)) for t, w in weights.items()))
    leads = reduce(lambda a, b: a + b, (F.col(f"_leads_{m}").cast("int") for m in MEASURES))
    label = F.when(leads >= 2, LEADS_ON_MORE)
    for name, (_, _, text) in MEASURES.items():
        label = label.when(F.col(f"_leads_{name}"), text)
    weakest = F.least(*(F.col(f"{m}_points") for m in MEASURES))
    label = label.when(weakest >= 0.5, GOOD_AT_ALL).otherwise(NOTHING_STANDS_OUT)
    best_first = of_period.orderBy(F.desc("total_score"), "expected_yearly_cost", "plan_id")
    return (
        scored.withColumn("total_score", F.round(total, 6))
        .withColumn("label", label)
        .withColumn("rank", F.row_number().over(best_first))
        .where(F.col("rank") <= KEEP)
        .select(
            PERIOD, "rank", "employee_id", "employer_id", "plan_id", "plan_year", "monthly_premium",
            "monthly_premium_after_allowance", F.col("medical_expenses").cast("decimal(12,2)").alias("expected_medical_cost"),
            "expected_yearly_cost", "bad_year_cost", "coverage_score", *(f"{m}_points" for m in MEASURES),
            "total_score", "label", "risk_tolerance", "plans_compared",
            F.when(F.col("is_frozen"), F.col("decided_at")).alias("decided_at"), "is_frozen",
            # Empty while the list is open. Today's date would be wrong tomorrow, because only what changed is written.
            F.when(F.col("is_frozen"), F.col("choice_date")).alias("choice_date"),
        )
    )  # fmt: skip
