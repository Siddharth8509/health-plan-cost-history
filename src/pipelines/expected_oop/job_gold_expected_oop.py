"""silver plans and benefits -> gold.expected_oop: expected yearly cost and risk per plan and kind of household.

The calculation itself is in calculator.py and its rules in SPEC.md. Working per kind of household, not per
person, keeps this table the same size however many employees there are.
"""

from __future__ import annotations

import argparse
import logging

import numpy as np
import pandas as pd
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from src.pipelines.expected_oop.calculator import (
    ASSUMPTIONS_FILE,
    HOUSEHOLDS,
    SIZES,
    Limits,
    Service,
    Shares,
    expected_cost,
    read_assumptions,
)
from src.sources.plan_feed.current import PIPELINE, checked_batch, scope, states_with_news
from src.utils import settings_file
from src.utils import spark as spark_utils
from src.utils.merge import replace_partitions
from src.utils.refusal import RefusedError, start
from src.utils.run_log import get_watermark, job_run, set_watermark

log = logging.getLogger(__name__)
TABLE = "expected_oop"
ASSUMPTIONS_STATE = "expected_oop_assumptions"
LIMIT_COLUMNS = {
    "deductible": "medical_deductible", "out_of_pocket": "medical_maximum_out_of_pocket",
    "drug_deductible": "drug_deductible", "drug_out_of_pocket": "drug_maximum_out_of_pocket",
}  # fmt: skip


def shares_of(plans: pd.DataFrame, benefits: pd.DataFrame, services: list[Service]) -> Shares:
    """The benefit rows as arrays of shape (plans, services)."""

    def matrix(column: str) -> np.ndarray:
        wide = benefits.pivot(index="plan_id", columns="benefit_name", values=column)
        wide = wide.reindex(index=plans["plan_id"], columns=[s.name for s in services])
        return wide.astype(float).to_numpy()

    covered = matrix("is_covered")
    return Shares(
        # An unknown cost counts as covered after the deductible at full price: the careful assumption.
        covered=np.nan_to_num(covered, nan=1.0).astype(bool),
        copay_before=matrix("copay_before_deduct"),
        copay_after=np.nan_to_num(matrix("copay_after_deduct")),
        coinsurance=np.where(np.isnan(covered), 1.0, np.nan_to_num(matrix("coinsurance")) / 100),
        first_visits=matrix("first_visits"),
        first_visits_copay=matrix("first_visits_copay"),
    )


def price_year(plans: pd.DataFrame, benefits: pd.DataFrame, services: list[Service]) -> pd.DataFrame:
    """One row per plan and household, for plans of one year."""
    if missing := set(plans["plan_id"]) - set(benefits["plan_id"]):
        raise RefusedError(
            f"{len(missing)} plans without benefits, for example {min(missing)}: their cost would be wrong"
        )
    limits = Limits(
        **{field: plans[[f"{column}_individual", f"{column}_family"]].astype(float).to_numpy()
           for field, column in LIMIT_COLUMNS.items()},
        # A plan that doesn't say counts as one without limits per person: the dearer assumption.
        per_person=(plans["embedded_deductible"] == True).to_numpy(),  # noqa: E712
    )  # fmt: skip
    cost, risk = expected_cost(limits, shares_of(plans, benefits, services), services)
    households = len(HOUSEHOLDS)
    result = pd.DataFrame(
        {
            "plan_id": np.repeat(plans["plan_id"].to_numpy(), households),
            "plan_year": np.repeat(plans["plan_year"].to_numpy(), households).astype("int32"),
            "state_code": np.repeat(plans["state_code"].to_numpy(), households),
            "household_size": np.tile(SIZES, len(plans)).astype("int32"),
        }
    )
    for i in range(HOUSEHOLDS.shape[1]):
        result[f"care_level_{i + 1}_count"] = np.tile(HOUSEHOLDS[:, i], len(plans)).astype("int32")
    result["medical_expenses"] = cost.round(2).ravel()
    result["risk"] = risk.round(2).ravel()
    return result


def run(spark: SparkSession) -> int:
    with job_run(PIPELINE, "gold", TABLE, "job_gold_expected_oop") as counts:
        dim_plans = spark.table("lakehouse.silver.dim_plans")
        checked = checked_batch()
        after = get_watermark(PIPELINE, "gold", TABLE)
        states = states_with_news(spark, ["plans"], after=after, up_to=checked)
        new_delivery = bool(states)
        if settings_file.has_changed(ASSUMPTIONS_STATE, ASSUMPTIONS_FILE):
            if after:
                counts.message = "assumptions.csv changed, so every plan is calculated again"
            rows = dim_plans.select("state_code", "plan_year").distinct().collect()
            states = [(r[0], r[1]) for r in rows]
        if not states:
            counts.skipped = True
            return 0
        area = scope(spark, states).toDF("state_code", "plan_year")

        def mine(df: DataFrame) -> DataFrame:
            return df.join(area, ["state_code", "plan_year"], "left_semi")

        plans = mine(dim_plans).toPandas()
        assumptions = read_assumptions()
        if missing := set(plans["plan_year"]) - set(assumptions):
            raise RefusedError(
                f"assumptions.csv has no usage and prices for {sorted(missing)}. See the skill load-plan-year."
            )
        wanted = {s.name for services in assumptions.values() for s in services}
        benefits = (
            mine(spark.table("lakehouse.silver.plan_benefit_design"))
            .where(F.col("is_in_network") & F.col("benefit_name").isin(*wanted))
            .toPandas()
        )
        counts.read = len(plans)
        frames = [
            price_year(
                plans[plans["plan_year"] == year], benefits[benefits["plan_year"] == year], assumptions[year]
            )
            for year in sorted(set(plans["plan_year"]))
        ]
        rows = spark.createDataFrame(pd.concat(frames)).withColumn("calculated_at", F.current_timestamp())
        counts.inserted = replace_partitions(
            spark, f"gold.{TABLE}", rows, ["plan_year", "state_code"], ["plan_id", "household_size"]
        )
        settings_file.remember(ASSUMPTIONS_STATE, ASSUMPTIONS_FILE)
        # Other assumptions are no reason: the plans are those of the same delivery, see gold_behind().
        if new_delivery:
            set_watermark(PIPELINE, "gold", TABLE, checked)
        return counts.inserted


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    spark = spark_utils.session("gold_expected_oop")
    changed = run(spark)
    spark.stop()
    spark_utils.report(changed)


if __name__ == "__main__":
    start(main)
