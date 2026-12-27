"""sync(): the one place that writes to silver and gold tables."""

from __future__ import annotations

import pytest
from pyspark.sql import DataFrame, SparkSession

from src.utils import merge
from src.utils import spark as spark_utils
from src.utils.merge import Changes, sync

pytestmark = pytest.mark.spark


def rows(spark: SparkSession, *data: tuple) -> DataFrame:
    return spark.createDataFrame(list(data), "id int, name string")


def keys(spark: SparkSession, *ids: int) -> DataFrame:
    return spark.createDataFrame([(i,) for i in ids], "id int")


def content(spark: SparkSession, table: str) -> list[tuple]:
    return [tuple(r) for r in spark.table(f"lakehouse.{table}").orderBy("id").collect()]


def test_inserts_updates_and_deletes_only_what_differs(spark: SparkSession) -> None:
    sync(
        spark,
        "gold.people",
        rows(spark, (1, "Ann"), (2, "Bob"), (3, None)),
        ["id"],
        ["name"],
        keys(spark, 1, 2, 3),
    )
    wanted = rows(spark, (1, "Ann"), (2, "Bobby"), (4, "Dee"))
    changes = sync(spark, "gold.people", wanted, ["id"], ["name"], keys(spark, 1, 2, 3, 4))
    assert changes == Changes(inserted=1, updated=1, deleted=1)
    assert content(spark, "gold.people") == [(1, "Ann"), (2, "Bobby"), (4, "Dee")]


def test_rows_outside_the_scope_are_left_alone(spark: SparkSession) -> None:
    sync(spark, "gold.scoped", rows(spark, (1, "Ann"), (2, "Bob")), ["id"], ["name"], keys(spark, 1, 2))
    changes = sync(spark, "gold.scoped", rows(spark, (1, "Anna")), ["id"], ["name"], keys(spark, 1))
    assert changes == Changes(updated=1)
    assert content(spark, "gold.scoped") == [(1, "Anna"), (2, "Bob")]


def test_empty_and_filled_are_different(spark: SparkSession) -> None:
    sync(spark, "gold.nulls", rows(spark, (1, None)), ["id"], ["name"], keys(spark, 1))
    assert sync(spark, "gold.nulls", rows(spark, (1, "Ann")), ["id"], ["name"], keys(spark, 1)).updated == 1
    assert sync(spark, "gold.nulls", rows(spark, (1, None)), ["id"], ["name"], keys(spark, 1)).updated == 1


def test_a_new_column_is_added_to_the_table(spark: SparkSession) -> None:
    sync(spark, "gold.wider", rows(spark, (1, "Ann"), (2, "Bob")), ["id"], ["name"], keys(spark, 1, 2))
    wider = spark.createDataFrame([(1, "Anna", "a@x.org")], "id int, name string, email string")
    sync(spark, "gold.wider", wider, ["id"], ["name"], keys(spark, 1))
    assert content(spark, "gold.wider") == [(1, "Anna", "a@x.org"), (2, "Bob", None)]


def test_an_update_keeps_the_moment_at_which_the_row_was_made(spark: SparkSession) -> None:
    def version(name: str, moment: str) -> DataFrame:
        return spark.createDataFrame(
            [(1, name, moment, moment)], "id int, name string, _created_at string, _updated_at string"
        )

    sync(spark, "gold.dated", version("Ann", "monday"), ["id"], ["name"], keys(spark, 1))
    changes = sync(spark, "gold.dated", version("Anna", "friday"), ["id"], ["name"], keys(spark, 1))
    assert changes == Changes(updated=1)
    assert content(spark, "gold.dated") == [(1, "Anna", "monday", "friday")]


def test_a_type_that_would_round_is_refused(spark: SparkSession) -> None:
    def price(kind: str) -> DataFrame:
        return spark.sql(f"SELECT 1 AS id, CAST('519.1251' AS {kind}) AS price")

    sync(spark, "gold.prices", price("decimal(12,2)"), ["id"], ["price"], keys(spark, 1))
    with pytest.raises(RuntimeError, match="price"):
        sync(spark, "gold.prices", price("decimal(12,4)"), ["id"], ["price"], keys(spark, 1))


@pytest.fixture
def nothing_yet(spark: SparkSession, monkeypatch: pytest.MonkeyPatch) -> str:
    """A platform on which nobody has made anything. As strict as the real catalog: no table without its layer."""
    catalog = "spark.sql.catalog.nothing_yet"
    spark.conf.set(catalog, "org.apache.iceberg.spark.SparkCatalog")
    spark.conf.set(f"{catalog}.catalog-impl", "org.apache.iceberg.inmemory.InMemoryCatalog")
    monkeypatch.setattr(merge, "CATALOG", "nothing_yet")
    monkeypatch.setattr(spark_utils, "CATALOG", "nothing_yet")
    return "nothing_yet"


def test_the_first_table_of_a_layer_needs_nobody_else(spark: SparkSession, nothing_yet: str) -> None:
    """On a clean platform the vendor's files come first, and the expected cost is the first table in gold."""
    assert sync(spark, "one.numbers", rows(spark, (1, "a")), ["id"], ["name"], keys(spark, 1)).inserted == 1
    assert merge.replace_partitions(spark, "two.numbers", rows(spark, (1, "a")), ["id"], ["name"]) == 1
    assert spark.table(f"{nothing_yet}.two.numbers").count() == 1
