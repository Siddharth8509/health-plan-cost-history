"""The gates between bronze, silver and gold: which batches of the vendor's files may go on."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from pyspark.sql import SparkSession

from src.sources.plan_feed import current, rebuild
from src.sources.plan_feed.current import PRICE_FILES, SILVER

pytestmark = pytest.mark.spark
AZ, TX = ("AZ", 2026), ("TX", 2026)


@pytest.fixture
def bronze(spark: SparkSession) -> Iterator[None]:
    """Batch 1 is the first delivery, batch 2 a correction for Texas."""
    for name in PRICE_FILES:
        rows = [("AZ", 2026, 1), ("TX", 2026, 1), ("TX", 2026, 2)]
        table = spark.createDataFrame(rows, "state string, year int, _batch_id bigint")
        table.writeTo(f"lakehouse.bronze.cdc_{name}").using("iceberg").createOrReplace()
    yield
    for name in PRICE_FILES:
        spark.sql(f"DROP TABLE lakehouse.bronze.cdc_{name}")


@pytest.fixture
def passed(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """The last batch that each table, and the check, has handled."""
    batches: dict[str, int] = {}
    monkeypatch.setattr(current, "get_watermark", lambda _pipeline, _layer, table: batches.get(table, 0))
    return batches


def test_silver_builds_what_is_new(spark, bronze, passed):
    assert current.news_for_silver(spark, "dim_plans") == [AZ, TX], "nothing was built yet"
    passed.update(dim_plans=1, plan_counts=1)
    assert current.news_for_silver(spark, "dim_plans") == [TX]
    passed.update(dim_plans=2, plan_counts=2)
    assert current.news_for_silver(spark, "dim_plans") == []


def test_silver_is_built_again_until_the_check_passes(spark, bronze, passed):
    # The table already holds batch 2, but the check refused it. Perhaps the code is repaired by now.
    passed.update(dim_plans=2, plan_counts=1)
    assert current.news_for_silver(spark, "dim_plans") == [TX]


def test_the_check_needs_all_silver_tables_from_the_same_delivery(spark, bronze, passed):
    passed.update(dim_plans=2, plan_benefit_design=1, plan_pricing_detailed=2)
    with pytest.raises(RuntimeError, match=r"^plan_benefit_design: not built from the last delivery"):
        current.silver_is_complete(spark)
    passed.update(plan_benefit_design=2)
    assert current.silver_is_complete(spark) == 2


def test_gold_takes_nothing_that_did_not_pass_the_check(spark, bronze, passed):
    passed.update(dict.fromkeys(SILVER, 1), plan_counts=1)
    checked = current.checked_batch()
    # Bronze already holds the correction for Texas, but silver doesn't. Gold must not think it has seen it.
    assert current.states_with_news(spark, ["plans"], after=1, up_to=checked) == []
    assert current.states_with_news(spark, ["plans"], after=0, up_to=checked) == [AZ, TX]

    passed.update(dict.fromkeys(SILVER, 2))  # silver was built, and the check failed or never ran
    with pytest.raises(RuntimeError, match="didn't pass the check plan_counts"):
        current.checked_batch()

    passed.update(plan_counts=2)
    assert current.states_with_news(spark, ["plans"], after=1, up_to=current.checked_batch()) == [TX]


def test_building_everything_again_goes_through_the_same_gate(spark, bronze, monkeypatch):
    built = {("silver", t): 2 for t in SILVER} | {("check", "plan_counts"): 2, ("gold", "medical_plans"): 2}
    marks = {(layer, t): 0 if layer in rebuild.LAYERS else batch for (layer, t), batch in built.items()}
    monkeypatch.setattr(
        current, "get_watermark", lambda _pipeline, layer, table: marks.get((layer, table), 0)
    )

    # A gold job that starts before silver was built again would only copy the old mistake, and then be done.
    assert current.states_with_news(spark, ["plans"], after=0, up_to=current.checked_batch()) == []
    for table in SILVER:
        assert current.news_for_silver(spark, table) == [AZ, TX]

    # Silver is built, and the check says that our repair made it worse.
    marks.update({("silver", t): 2 for t in SILVER})
    with pytest.raises(RuntimeError, match="didn't pass the check plan_counts"):
        current.checked_batch()
    assert current.news_for_silver(spark, "dim_plans") == [AZ, TX], (
        "after the next repair it is built once more"
    )


def test_costs_of_a_newer_delivery_than_the_plans_are_noticed(passed):
    """The costs are written first. If the catalogue fails after that, they belong to plans that gold doesn't have yet."""
    catalogue = ("medical_plans", "plan_benefits_standardized", "plan_pricing_zip")
    assert current.gold_behind() == [], "nothing was built yet"
    passed.update(dict.fromkeys(catalogue, 4), expected_oop=4)
    assert current.gold_behind() == []
    passed.update(expected_oop=5)
    assert current.gold_behind() == list(catalogue)
    passed.update(medical_plans=5, plan_benefits_standardized=5)
    assert current.gold_behind() == ["plan_pricing_zip"]
    passed.update(plan_pricing_zip=5)
    assert current.gold_behind() == []
    passed.update(plan_pricing_zip=6)  # a delivery with other prices and the same plans
    assert current.gold_behind() == []
