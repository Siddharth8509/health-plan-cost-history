"""Trino writes to our tables too: dbt builds the reports with it, and a person may correct a row. Spark must be able to read that."""

from __future__ import annotations

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

pytestmark = pytest.mark.spark


def test_a_column_without_any_value_can_be_read(spark, namespace, tmp_path):
    """Trino stores text as DELTA_LENGTH_BYTE_ARRAY. Iceberg 1.11's fast reader stops at a page of it that has no value:
    "Index 0 out of bounds for length 0". So docker/spark/spark-defaults.conf turns that reader off."""
    file = tmp_path / "from_trino.parquet"
    row = pa.table({"id": pa.array([1], pa.int32()), "suffix": pa.array([None], pa.string())})
    encoding = {"id": "PLAIN", "suffix": "DELTA_LENGTH_BYTE_ARRAY"}
    pq.write_table(row, file, use_dictionary=False, column_encoding=encoding)
    spark.sql(f"CREATE TABLE lakehouse.{namespace}.corrected (id int, suffix string) USING iceberg")
    spark.sql(
        f"CALL lakehouse.system.add_files(table => '{namespace}.corrected', source_table => '`parquet`.`{file}`')"
    )
    assert spark.table(f"lakehouse.{namespace}.corrected").collect() == [(1, None)]
