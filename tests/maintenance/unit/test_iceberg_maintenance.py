from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.maintenance.job_iceberg_maintenance import LOG_DAYS, SCHEMAS, care_for, tables_in

pytestmark = pytest.mark.spark
DAY = 86_400


def data_files(spark, table):
    return spark.table(f"lakehouse.{table}.files").count()


def test_small_files_are_merged_and_no_row_changes(spark, namespace):
    table = f"{namespace}.visits"
    for i in range(6):
        write = spark.createDataFrame([(i, f"row {i}")], "id int, text string").writeTo(f"lakehouse.{table}")
        write.append() if i else write.using("iceberg").create()
    before = sorted(spark.table(f"lakehouse.{table}").collect())
    folder = Path(spark.table(f"lakehouse.{table}.files").first()["file_path"].removeprefix("file:")).parent
    lost = folder / "left-by-a-killed-job.parquet"
    recent = folder / "job-still-running.parquet"
    for file in (lost, recent):
        file.write_bytes(b"x")
    os.utime(lost, (time.time() - 5 * DAY,) * 2)

    now = datetime.now(timezone.utc)
    done = care_for(spark, table, now + timedelta(minutes=1), now - timedelta(days=3))

    assert done["merged"] == 6
    assert done["into"] == data_files(spark, table) == 1
    assert sorted(spark.table(f"lakehouse.{table}").collect()) == before
    assert not lost.exists(), "a file no version knows about should be gone"
    assert recent.exists(), "a young file may belong to a running job"
    assert spark.table(f"lakehouse.{table}.snapshots").count() == 5, "the last five versions stay"


def test_recent_versions_stay_readable(spark, namespace):
    table = f"{namespace}.kept"
    for i in range(8):
        write = spark.createDataFrame([(i,)], "id int").writeTo(f"lakehouse.{table}")
        write.append() if i else write.using("iceberg").create()
    now = datetime.now(timezone.utc)
    care_for(spark, table, now - timedelta(days=14), now - timedelta(days=3))
    versions = [
        r[0]
        for r in spark.sql(
            f"SELECT snapshot_id FROM lakehouse.{table}.snapshots ORDER BY committed_at"
        ).collect()
    ]
    assert spark.sql(f"SELECT * FROM lakehouse.{table} VERSION AS OF {versions[0]}").count() == 1


def test_only_existing_schemas_are_visited(spark, namespace):
    spark.createDataFrame([(1,)], "id int").writeTo(f"lakehouse.{namespace}.one").using("iceberg").create()
    assert tables_in(spark, (namespace, "schema_that_does_not_exist")) == [f"{namespace}.one"]


def test_every_schema_that_dbt_writes_to_is_visited():
    dbt = Path(__file__).parents[3] / "dbt"
    written = re.findall(r"^\s+\+?schema: (\w+)", (dbt / "profiles.yml").read_text(encoding="utf-8"), re.M)
    written += re.findall(r"^\s+\+schema: (\w+)", (dbt / "dbt_project.yml").read_text(encoding="utf-8"), re.M)
    assert written, "the settings of dbt look different now"
    assert {*written, "bronze", "silver", "gold", "reports"} <= set(SCHEMAS)


def test_the_clean_up_of_the_run_log_fits_its_tables():
    """A wrong name would only be noticed on a Sunday night."""
    sql = (Path(__file__).parents[3] / "docker/platform-db/sql/ops.sql").read_text(encoding="utf-8")
    tables = dict(re.findall(r"CREATE TABLE (\w+) \((.*?)\n\);", sql, re.S))
    for table, (column, days) in LOG_DAYS.items():
        assert re.search(rf"^\s+{column}\s+timestamptz", tables[table], re.M), table
        assert days >= 90
    # What a job needs to know to go on. Without its row, a file would be loaded a second time.
    assert not {"loaded_file", "watermark", "platform_state", "capture_status"} & set(LOG_DAYS)
