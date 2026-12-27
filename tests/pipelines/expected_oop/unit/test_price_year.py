"""From the cleaned plans and benefits to the rows of gold.expected_oop."""

from __future__ import annotations

from collections.abc import Generator, Iterator
from contextlib import contextmanager

import pandas as pd
import pytest
from pyspark.sql import SparkSession

from src.pipelines.expected_oop import job_gold_expected_oop as job
from src.pipelines.expected_oop.calculator import Service
from src.pipelines.expected_oop.job_gold_expected_oop import price_year
from src.utils.run_log import Counts

VISIT = Service("primary_care_physician", False, (1.0, 1.0, 1.0, 1.0), 200.0)


def plan(plan_id: str, embedded: bool | None = None) -> dict:
    """Deductible 1,000 and maximum 5,000 for one person, and twice that for a family."""
    limits = {"medical_deductible": 1000, "medical_maximum_out_of_pocket": 5000}
    one = {f"{name}_individual": value for name, value in limits.items()}
    family = {f"{name}_family": 2 * value for name, value in limits.items()}
    drugs = ("drug_deductible", "drug_maximum_out_of_pocket")
    shared = {f"{name}_{who}": None for name in drugs for who in ("individual", "family")}
    return {
        "plan_id": plan_id, "plan_year": 2026, "state_code": "AZ", "embedded_deductible": embedded, **one, **family, **shared,
    }  # fmt: skip


def benefit(plan_id: str) -> dict:
    return {
        "plan_id": plan_id, "plan_year": 2026, "benefit_name": VISIT.name, "is_covered": True, "copay_before_deduct": 25.0,
        "copay_after_deduct": 25.0, "coinsurance": 0.0, "first_visits": None, "first_visits_copay": None,
    }  # fmt: skip


def test_one_row_per_plan_and_kind_of_household() -> None:
    rows = price_year(
        pd.DataFrame([plan("a"), plan("b", True)]), pd.DataFrame([benefit("a"), benefit("b")]), [VISIT]
    )
    assert len(rows) == 2 * 209
    assert set(rows.loc[rows["household_size"] == 3, "medical_expenses"]) == {75}, (
        "three people, one visit each, $25"
    )


def test_a_plan_without_benefits_stops_the_calculation() -> None:
    """Every visit would count as "unknown, at full price", and the plan would look far too dear."""
    with pytest.raises(RuntimeError, match="1 plans without benefits, for example b"):
        price_year(pd.DataFrame([plan("a"), plan("b")]), pd.DataFrame([benefit("a")]), [VISIT])


@pytest.fixture
def silver(spark: SparkSession) -> Iterator[None]:
    """One plan with one benefit, and nothing in gold yet."""
    text = {"plan_id", "state_code", "benefit_name"}
    yes_or_no = {"embedded_deductible", "is_covered", "is_in_network"}

    def write(table: str, row: dict) -> None:
        types = {c: "string" if c in text else "boolean" if c in yes_or_no else "double" for c in row}
        types["plan_year"] = "int"
        values = tuple(float(v) if types[c] == "double" and v is not None else v for c, v in row.items())
        rows = spark.createDataFrame([values], ", ".join(f"{c} {t}" for c, t in types.items()))
        rows.writeTo(f"lakehouse.silver.{table}").using("iceberg").createOrReplace()

    write("dim_plans", plan("a"))
    write("plan_benefit_design", {**benefit("a"), "state_code": "AZ", "is_in_network": True})
    yield
    for table in ("silver.dim_plans", "silver.plan_benefit_design", "gold.expected_oop"):
        spark.sql(f"DROP TABLE IF EXISTS lakehouse.{table}")


@pytest.mark.spark
@pytest.mark.parametrize(("news", "bookmark"), [([("AZ", 2026)], 5), ([], 4)])
def test_only_a_new_delivery_moves_the_bookmark(
    spark: SparkSession, silver: None, monkeypatch: pytest.MonkeyPatch, news: list, bookmark: int
) -> None:
    """Other assumptions change every cost, but the plans stay those of the same delivery. A bookmark that moves would say
    that the catalogue is behind, and the ranking would wait for a delivery that is in it already."""
    marks = {"expected_oop": 4}

    @contextmanager
    def job_run(*_: str) -> Generator[Counts]:
        yield Counts()

    for name, value in {
        "job_run": job_run,
        "checked_batch": lambda: 5,
        "states_with_news": lambda *_, **__: news,
        "read_assumptions": lambda: {2026: [VISIT]},
        "get_watermark": lambda _pipeline, _layer, table: marks[table],
        "set_watermark": lambda _pipeline, _layer, table, batch: marks.update({table: batch}),
    }.items():
        monkeypatch.setattr(job, name, value)
    monkeypatch.setattr(job.settings_file, "has_changed", lambda *_: True)
    monkeypatch.setattr(job.settings_file, "remember", lambda *_: None)
    assert job.run(spark) == 209, "one row for every kind of household"
    assert marks == {"expected_oop": bookmark}
