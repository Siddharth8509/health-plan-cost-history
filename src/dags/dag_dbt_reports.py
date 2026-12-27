"""The reports: rebuilt with dbt after every run of the recommendations, tested, and only then published.

Also once a day by the clock (06:45 UTC, half an hour after the recommendations). The reports say who is covered today
and which window closed yesterday. That has to move on too when the recommendations failed and called nobody.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from airflow.sdk import dag
from airflow.timetables.assets import AssetOrTimeSchedule
from airflow.timetables.trigger import CronTriggerTimetable

from src.dags.helpers.assets import RECOMMENDATIONS
from src.dags.helpers.callbacks import RECORD_RUN
from src.dags.helpers.jobs import dbt_job, history_is_loaded
from src.dags.helpers.names import PIPELINES
from src.dags.helpers.steps import stop_if_check_failed


@dag(
    dag_display_name=PIPELINES["dag_dbt_reports"],
    schedule=AssetOrTimeSchedule(
        timetable=CronTriggerTimetable("45 6 * * *", timezone="UTC"), assets=[RECOMMENDATIONS]
    ),
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(hours=1),
    tags=["reports", "when data changes", "daily"],
    doc_md=__doc__,
    **RECORD_RUN,
)
def dag_dbt_reports() -> None:
    # One report looks back into the history, and dbt can't see a gap or an overlap there. The check can.
    history_is_right = stop_if_check_failed("scd2_valid")
    # Seeds, snapshot, models and tests in the right order, in a schema that nobody reads. When a test fails, nothing is
    # published: people and dashboards keep the reports of the last good build. Testing again gives the same answer,
    # hence no retries.
    build = dbt_job("build", "build", retries=0)
    history_is_loaded() >> history_is_right >> dbt_job("freshness", "freshness") >> build


dag_dbt_reports()
