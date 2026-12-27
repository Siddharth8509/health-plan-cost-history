"""Every day: does gold still equal the HR database, does our history agree with the application's own log, and is
the history of every table free of gaps?"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from airflow.providers.standard.operators.trigger_dagrun import TriggerDagRunOperator
from airflow.sdk import dag

from src.dags.helpers.callbacks import RECORD_RUN
from src.dags.helpers.jobs import history_is_loaded, spark_job
from src.dags.helpers.names import PIPELINES, STEPS


@dag(
    dag_display_name=PIPELINES["dag_data_quality"],
    schedule="40 5 * * *",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(hours=2),
    tags=["checks", "daily"],
    doc_md=__doc__,
    **RECORD_RUN,
)
def dag_data_quality() -> None:
    # First bring gold up to date. Changes that arrive after that are recognised and left out of the comparison.
    refresh = TriggerDagRunOperator(
        task_id="refresh_hr_gold",
        task_display_name=STEPS["refresh_hr_gold"],
        trigger_dag_id="dag_hr_history",
        wait_for_completion=True,
        poke_interval=20,
        allowed_states=["success"],
        failed_states=["failed"],
    )
    compare = spark_job("compare_with_source", "quality/job_compare_source.py", retries=0)
    # Every table, also those that got no changes. The hourly check leaves them out.
    check = spark_job("check_scd2", "quality/job_check_scd2.py", "--all", retries=0)
    history_is_loaded() >> refresh >> [check, compare]


dag_data_quality()
