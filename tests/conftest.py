"""Shared test tools. The Spark session writes real Iceberg tables to a temporary folder: no network needed."""

from __future__ import annotations

from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import pytest
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql.conversion import LocalDataToArrowConversion
from pyspark.sql.types import StructType, _make_type_verifier


def small_tables(create: Callable[..., DataFrame]) -> Callable[..., DataFrame]:
    """`createDataFrame` that hands over a finished table. Otherwise every query starts Python processes to read the rows
    of each of its tables, and for five rows that takes longer than the query itself."""

    def create_table(data: Any, schema: Any = None, *args: Any, **options: Any) -> DataFrame:
        if isinstance(data, list) and data and isinstance(schema, str | StructType):
            columns = StructType.fromDDL(schema) if isinstance(schema, str) else schema
            check = _make_type_verifier(columns)  # as strict as Spark: 1 is no double, and 1.0 is
            for row in data:
                check(row)
            data, schema = LocalDataToArrowConversion.convert(data, columns, False), columns
        return create(data, schema, *args, **options)

    return create_table


@pytest.fixture(scope="session")
def spark(tmp_path_factory: pytest.TempPathFactory) -> Generator[SparkSession]:
    warehouse: Path = tmp_path_factory.mktemp("warehouse")
    catalog = "spark.sql.catalog.lakehouse"
    session = (
        SparkSession.builder.appName("unit-tests")
        .master("local[2]")
        .config("spark.driver.memory", "1g")
        .config("spark.sql.shuffle.partitions", "2")
        .config("spark.default.parallelism", "2")
        # Compiling a query costs more than running it when a table has five rows.
        .config("spark.sql.codegen.wholeStage", "false")
        .config("spark.sql.adaptive.enabled", "false")
        # Spark looks up the calling line of every F.col() and F.when(), for its error messages. pytest shows it anyway.
        .config("spark.python.sql.dataFrameDebugging.enabled", "false")
        # The same for Java: quick translation, no optimising. That also shrinks its code cache, so set the usual size.
        .config(
            "spark.driver.extraJavaOptions",
            "-Duser.timezone=UTC -XX:TieredStopAtLevel=1 -XX:ReservedCodeCacheSize=240m -XX:+UseSerialGC",
        )
        .config("spark.ui.enabled", "false")
        .config(f"{catalog}.type", "hadoop")
        .config(f"{catalog}.io-impl", "org.apache.iceberg.hadoop.HadoopFileIO")
        .config(f"{catalog}.warehouse", str(warehouse))
        .getOrCreate()
    )
    session.createDataFrame = small_tables(session.createDataFrame)
    for layer in ("bronze", "silver", "gold"):
        session.sql(f"CREATE NAMESPACE IF NOT EXISTS lakehouse.{layer}")
    yield session
    session.stop()


@pytest.fixture
def namespace(spark: SparkSession, request: pytest.FixtureRequest) -> str:
    """A schema of its own for one test."""
    name = request.node.name.replace("[", "_").replace("]", "")
    spark.sql(f"CREATE NAMESPACE IF NOT EXISTS lakehouse.{name}")
    return name
