"""Pipeline 1, every hour: changes in the HR application become history (silver) and current rows (gold)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from airflow.sdk import dag

from src.dags.helpers.assets import HR_GOLD
from src.dags.helpers.callbacks import RECORD_RUN
from src.dags.helpers.jobs import announce, history_is_loaded
from src.dags.helpers.names import PIPELINES
from src.dags.helpers.steps import hr_steps


@dag(
    dag_display_name=PIPELINES["dag_hr_history"],
    schedule="5 * * * *",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(minutes=55),
    tags=["pipeline 1", "hourly"],
    doc_md=__doc__,
    **RECORD_RUN,
)
def dag_hr_history() -> None:
    ready = history_is_loaded()
    gold = hr_steps()
    first = gold.dag.get_task("bronze_hr")
    ready >> first
    announce(HR_GOLD, [gold.output])


dag_hr_history()
