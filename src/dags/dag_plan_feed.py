"""Pipeline 2, first half, every night: vendor files become a priced plan catalogue.

A delivery is looked at twice. Before it is loaded: are all files there, and complete? And after it is cleaned: did plans or
prices disappear? Only then the catalogue changes. If something is wrong, everybody goes on with the last good one, and
this DAG fails every night until somebody has solved it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from airflow.sdk import dag

from src.dags.helpers.assets import PLAN_GOLD
from src.dags.helpers.callbacks import RECORD_RUN
from src.dags.helpers.jobs import announce, history_is_loaded
from src.dags.helpers.names import PIPELINES
from src.dags.helpers.steps import plan_steps


@dag(
    dag_display_name=PIPELINES["dag_plan_feed"],
    schedule="30 2 * * *",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(hours=2),
    tags=["pipeline 2", "nightly"],
    doc_md=__doc__,
    **RECORD_RUN,
)
def dag_plan_feed() -> None:
    ready = history_is_loaded()
    steps = plan_steps()
    ready >> steps["bronze_plan_feed"]
    announce(PLAN_GOLD, [steps["gold_expected_oop"].output, steps["gold_plan_catalogue"].output])


dag_plan_feed()
