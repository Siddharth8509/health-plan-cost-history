"""Every week: merge small files, forget old table versions, and trim the run log."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from airflow.sdk import dag

from src.dags.helpers.callbacks import RECORD_RUN
from src.dags.helpers.jobs import history_is_loaded, spark_job
from src.dags.helpers.names import PIPELINES


@dag(
    dag_display_name=PIPELINES["dag_iceberg_maintenance"],
    schedule="15 3 * * 0",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(hours=3),
    tags=["maintenance", "weekly"],
    doc_md=__doc__,
    **RECORD_RUN,
)
def dag_iceberg_maintenance() -> None:
    # One step for all tables, about 140 of them. Half an hour is left to wait for a job that is still at work.
    history_is_loaded() >> spark_job(
        "maintain_tables",
        "maintenance/job_iceberg_maintenance.py",
        execution_timeout=timedelta(hours=2, minutes=30),
    )


dag_iceberg_maintenance()
