"""The gate between the cleaned plans and everything that people see."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

import pytest
from pyspark.sql import SparkSession

from src.quality import job_check_plan_counts as job
from src.utils.run_log import Counts


@pytest.mark.parametrize(
    ("now", "lost"),
    [({"AZ 2026": 70}, {}), ({"AZ 2026": 69}, {"AZ 2026": "100 -> 69"}), ({"TX 2026": 5}, {"AZ 2026": "100 -> 0"})],
    ids=["exactly 30% fewer", "one more", "a whole state"],
)  # fmt: skip
def test_more_than_30_percent_fewer_plans_is_too_many(now: dict, lost: dict) -> None:
    assert job.shrunk({"AZ 2026": 100}, now) == lost


class Log:
    """What the check reads from and writes to the run log."""

    def __init__(self) -> None:
        self.last_good: dict[str, int] = {}
        self.results: list[tuple] = []
        self.accepted: dict[str, dict] = {}
        self.used: list[tuple] = []
        self.batch = 0

    @contextmanager
    def job_run(self, *_: str) -> Iterator[Counts]:
        yield Counts()

    def passed(self, _pipeline: str, _layer: str, _table: str, batch: int) -> None:
        self.batch = batch


@pytest.fixture
def log(spark: SparkSession, monkeypatch: pytest.MonkeyPatch) -> Iterator[Log]:
    """Ten plans on sale in Arizona, all with a price, from the delivery of 1 June. That is batch 7."""
    kept = Log()
    plans = [(f"P{n}", 2026, "AZ", None) for n in range(10)]
    tables(spark, plans, prices=[p[0] for p in plans])
    delivered = spark.createDataFrame(
        [("AZ", 2026, date(2025, 10, 15)), ("AZ", 2026, date(2026, 6, 1))],
        "state string, year int, _valid_from date",
    )
    monkeypatch.setattr(job, "bronze", lambda *_: delivered)
    monkeypatch.setattr(job, "silver_is_complete", lambda _: 7)
    monkeypatch.setattr(job, "job_run", kept.job_run)
    monkeypatch.setattr(job, "last_good_counts", lambda: kept.last_good)
    monkeypatch.setattr(job, "record_check", lambda *a, details: kept.results.append((*a, details)))
    monkeypatch.setattr(
        job, "accepted_loss", lambda day, state, year: kept.accepted.get(f"{day} {state} {year}")
    )
    monkeypatch.setattr(job, "use_acceptance", lambda *delivery: kept.used.append(delivery))
    monkeypatch.setattr(job, "get_watermark", lambda *_: kept.batch)
    monkeypatch.setattr(job, "set_watermark", kept.passed)
    yield kept
    for name in ("dim_plans", "plan_pricing_detailed"):
        spark.sql(f"DROP TABLE lakehouse.silver.{name}")


def tables(spark: SparkSession, plans: list[tuple], prices: list[str]) -> None:
    """Plans as (id, year, state, withdrawn on), and the plans that have a price."""
    spark.createDataFrame(
        plans, "plan_id string, plan_year int, state_code string, available_to date"
    ).writeTo("lakehouse.silver.dim_plans").using("iceberg").createOrReplace()
    spark.createDataFrame([(p, 2026) for p in prices], "plan_id string, plan_year int").writeTo(
        "lakehouse.silver.plan_pricing_detailed"
    ).using("iceberg").createOrReplace()


@pytest.mark.spark
def test_a_good_delivery_opens_the_gate(spark: SparkSession, log: Log) -> None:
    log.last_good = {"AZ 2026": 11}
    job.run(spark)
    assert log.batch == 7
    ((check, table, _, failed, details),) = log.results
    assert (check, table, failed, details["counts"]) == ("plan_counts", "dim_plans", 0, {"AZ 2026": 10})


@pytest.mark.spark
def test_too_few_plans_keep_the_gate_closed_until_somebody_accepts_it(spark: SparkSession, log: Log) -> None:
    log.last_good = {"AZ 2026": 20}
    with pytest.raises(RuntimeError, match="20 -> 10"):
        job.run(spark)
    assert (log.batch, log.used) == (0, []), "gold must not take this batch"

    log.accepted["2026-06-01 AZ 2026"] = {"by": "Robin"}
    job.run(spark)
    assert log.batch == 7
    assert log.results[-1][4]["accepted"] == {"AZ 2026": {"plans": "20 -> 10", "by": "Robin"}}
    assert log.used == [("2026-06-01", "AZ", 2026)], "an acceptance counts once"


@pytest.mark.spark
def test_every_plan_on_sale_needs_a_price_but_a_withdrawn_one_does_not(spark: SparkSession, log: Log) -> None:
    sold, gone = ("sold", 2026, "AZ", None), ("gone", 2026, "AZ", date(2026, 6, 1))
    tables(spark, [sold, gone], prices=["sold"])
    job.run(spark)
    assert log.results[-1][4]["unpriced"] == 0

    log.batch = 0
    tables(spark, [sold, gone], prices=["gone"])
    with pytest.raises(RuntimeError, match="1 plans have no price"):
        job.run(spark)
    assert log.batch == 0
