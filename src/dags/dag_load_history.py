"""Once, after a clean start: plays October 2025 to today, in the order in which it happened.

`run.cmd load-history` first puts the files in place and then starts this DAG. It stops at the moments that matter:

1. HR changes up to 31 May 2026, with the vendor's first delivery. Recommendations as of that day.
2. The vendor's corrected files of 1 June 2026, with recommendations as of that day: who still had to choose got the
   corrected plans. Then HR changes up to 14 October 2026.
3. The 2027 plans of 15 October 2026, then everything up to today, compared with the HR database row by row.

The dbt snapshot runs after every delivery, because it can only remember what it has seen. The order is in
`helpers/order.py`; the integration tests start their platform the same way.

This works once. Later it would calculate lists as of days long gone, over lists that people have already decided on.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from airflow.sdk import chain, dag, task

from src.dags.helpers.assets import RECOMMENDATIONS
from src.dags.helpers.callbacks import RECORD_RUN
from src.dags.helpers.jobs import dbt_job, spark_job
from src.dags.helpers.names import PIPELINES, STEPS
from src.dags.helpers.order import FIRST_LOAD, PLANS
from src.dags.helpers.steps import as_box


@dag(
    dag_display_name=PIPELINES["dag_load_history"],
    schedule=None,
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(hours=3),
    tags=["first start", "by hand"],
    doc_md=__doc__,
    **RECORD_RUN,
)
def dag_load_history() -> None:
    @task(task_display_name=STEPS["files_are_in_place"])
    def files_are_in_place() -> None:
        from src.utils.run_log import get_state

        if get_state("history_loaded") is not None:
            raise RuntimeError(
                "The history is already loaded, and the regular updates are running. To start again from nothing: "
                "run.cmd reset, then up and load-history"
            )
        if get_state("source_loaded") is None:
            raise RuntimeError("Start this with run.cmd load-history, which prepares the files first")

    @task(outlets=[RECOMMENDATIONS], task_display_name=STEPS["switch_on_scheduled_dags"])
    def switch_on_scheduled_dags() -> None:
        """From here on the hourly and nightly DAGs do real work. Also starts the reports."""
        from src.utils.run_log import set_state

        set_state("history_loaded", datetime.now(timezone.utc).isoformat())

    steps: list[Any] = [files_are_in_place()]
    for part in FIRST_LOAD:
        if part == FIRST_LOAD[-1]:
            steps.append(spark_job("compare_with_source", "quality/job_compare_source.py", retries=0))
        steps.append(as_box(part))
        if part.stages == PLANS:
            steps.append(dbt_job(part.name.replace("vendor", "snapshot"), "snapshot"))
    chain(*steps, switch_on_scheduled_dags())


dag_load_history()
