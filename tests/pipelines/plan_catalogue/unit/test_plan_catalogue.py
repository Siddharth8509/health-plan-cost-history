"""The coverage score, and which prices reach gold."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest
from pyspark.sql import DataFrame, SparkSession

from src.pipelines.plan_catalogue.job_gold_plan_catalogue import (
    BENEFIT_OF,
    pricing_by_zip,
    standardized_benefits,
)
from src.pipelines.plan_catalogue.score import read_score

pytestmark = pytest.mark.spark


def plans(spark: SparkSession, *rows: tuple) -> DataFrame:
    """Rows of (plan, state, network, deductible, yearly maximum, withdrawn on)."""
    return spark.createDataFrame(
        [(p, 2026, *r) for p, *r in rows],
        "plan_id string, plan_year int, state_code string, plan_type string, medical_deductible_individual double, "
        "medical_maximum_out_of_pocket_individual double, available_to date",
    )


def benefits(spark: SparkSession, **copay_of_plan: float | None) -> DataFrame:
    """Every benefit of a plan has the same copay from the first visit on. None: only after the deductible."""
    rows = [
        (plan, 2026, name, True, copay, None, "text")
        for plan, copay in copay_of_plan.items()
        for name in BENEFIT_OF.values()
    ]
    return spark.createDataFrame(
        rows, "plan_id string, plan_year int, benefit_name string, is_in_network boolean, copay_before_deduct double, first_visits_copay double, raw_text string"
    )  # fmt: skip


def scores(found: DataFrame) -> dict[str, float]:
    return {r.plan_id: r.coverage_score for r in found.collect()}


def test_a_richer_plan_has_a_higher_score(spark):
    found = scores(
        standardized_benefits(
            plans(spark, ("rich", "AZ", "PPO", 500.0, 4000.0, None), ("middle", "AZ", "EPO", 3000.0, 7000.0, None), ("lean", "AZ", "HMO", 7500.0, 9200.0, None)),
            benefits(spark, rich=10.0, middle=40.0, lean=None),
            read_score(),
        )
    )  # fmt: skip
    assert found["rich"] > found["middle"] > found["lean"]
    assert found["rich"] > 0 > found["lean"]


def test_a_withdrawn_plan_is_scored_but_does_not_move_the_average(spark):
    on_sale = [("a", "AZ", "HMO", 1000.0, 5000.0, None), ("b", "AZ", "HMO", 3000.0, 7000.0, None)]
    gone = ("gone", "AZ", "HMO", 9000.0, 9200.0, date(2026, 6, 1))
    without = scores(
        standardized_benefits(plans(spark, *on_sale), benefits(spark, a=20.0, b=40.0), read_score())
    )
    with_it = scores(
        standardized_benefits(
            plans(spark, *on_sale, gone), benefits(spark, a=20.0, b=40.0, gone=50.0), read_score()
        )
    )
    assert {p: with_it[p] for p in without} == without
    assert with_it["gone"] < without["b"]


def test_the_numbers_in_the_file_decide(spark):
    """Low deductible and expensive visits, or the other way round: that depends on the weights."""
    two = plans(
        spark,
        ("cheap start", "AZ", "HMO", 0.0, 5000.0, None),
        ("cheap visits", "AZ", "HMO", 5000.0, 5000.0, None),
    )
    copays = benefits(spark, **{"cheap start": 90.0, "cheap visits": 10.0})
    normal = read_score()
    assert scores(standardized_benefits(two, copays, normal))["cheap start"] > 0

    visits_count = replace(normal, weights={**normal.weights, "deductible": 0.1})
    assert scores(standardized_benefits(two, copays, visits_count))["cheap start"] < 0


def test_the_only_plan_in_a_state_is_average(spark):
    found = standardized_benefits(
        plans(spark, ("only", "NM", "HMO", 1000.0, 5000.0, None)), benefits(spark, only=20.0), read_score()
    )
    assert scores(found) == {"only": 0.0}


def test_a_refused_plan_has_no_price_in_gold(spark):
    prices = spark.createDataFrame(
        [("a", 2026, "AZ", "85001", "04013", 30, 100.0, "AZ-01"), ("refused", 2026, "AZ", "85001", "04013", 30, 200.0, "AZ-01")],
        "plan_id string, plan_year int, state_code string, zip_code string, fips_code string, age int, base_premium double, rating_area_id string",
    ).selectExpr("*", "current_timestamp() AS _updated_at")  # fmt: skip
    known = plans(spark, ("a", "AZ", "HMO", 0.0, 0.0, None))
    (row,) = pricing_by_zip(prices, known).collect()
    assert (row.plan_id, row.base_premium, row.rating_area) == ("a", 100, "AZ-01")
