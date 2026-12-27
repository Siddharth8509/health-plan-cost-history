"""Pipeline 2, second half: whenever people or plans changed, rank plans again and publish the result.

Also once a day when nothing changed, just after midnight where the employers are (06:15 UTC). Time passes too: a window
that closed yesterday has to freeze its lists, and the reports, which follow every run, have to show today.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from airflow.sdk import dag, task
from airflow.timetables.assets import AssetOrTimeSchedule
from airflow.timetables.trigger import CronTriggerTimetable

from src.dags.helpers.assets import HR_GOLD, PLAN_GOLD, RECOMMENDATIONS
from src.dags.helpers.callbacks import RECORD_RUN
from src.dags.helpers.jobs import history_is_loaded
from src.dags.helpers.names import PIPELINES, STEPS
from src.dags.helpers.steps import recommendation_steps


@dag(
    dag_display_name=PIPELINES["dag_recommendations"],
    schedule=AssetOrTimeSchedule(
        timetable=CronTriggerTimetable("15 6 * * *", timezone="UTC"), assets=(HR_GOLD | PLAN_GOLD)
    ),
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(hours=1),
    tags=["pipeline 2", "when data changes", "daily"],
    doc_md=__doc__,
    **RECORD_RUN,
)
def dag_recommendations() -> None:
    # The reports also show HR data and today's date, so they follow every run, even when no list changed.
    @task(outlets=[RECOMMENDATIONS], task_display_name=STEPS["announce"])
    def announce() -> None:
        """Starts the reports."""

    steps = recommendation_steps()
    history_is_loaded() >> steps["gold_plan_recommendations"]
    steps["publish_recommendations"] >> announce()


dag_recommendations()
