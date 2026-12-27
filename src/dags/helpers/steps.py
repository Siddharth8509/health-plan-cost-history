"""The steps of each pipeline, used by the scheduled DAGs and by the history replay. Their order is in order.py."""

from __future__ import annotations

from typing import Any

from airflow.sdk import task, task_group
from airflow.sdk.exceptions import AirflowFailException

from src.dags.helpers.jobs import spark_job
from src.dags.helpers.names import STEPS
from src.dags.helpers.order import HR, PLANS, PUBLISHING, RANKING, Part, Stages


def in_order(stages: Stages, day: str | None = None) -> dict[str, Any]:
    """One task per job, and every stage after the one before. `day` is where a replay stops."""
    tasks: dict[str, Any] = {}
    before: list[Any] = []
    for stage in stages:
        now = []
        for job in stage:
            # A broken history or delivery is a mistake in the code or the data. Trying again only hides it for a while.
            options = {"retries": 0} if job.is_check else {}
            tasks[job.step] = spark_job(job.step, job.file, *job.arguments(day), **options)
            now.append(tasks[job.step])
            for earlier in before:
                earlier >> tasks[job.step]
        before = now
    return tasks


def hr_steps() -> Any:
    """Change files -> bronze -> silver (SCD2) -> check -> gold. Returns the gold task."""
    return in_order(HR)["gold_hr"]


def plan_steps() -> dict[str, Any]:
    """Vendor files -> bronze -> three silver tables -> check -> expected cost -> gold catalogue. Returns all tasks."""
    return in_order(PLANS)


def recommendation_steps() -> dict[str, Any]:
    """Ranking -> publish to the application's database. Returns all tasks."""
    return in_order(RANKING + PUBLISHING)


def as_box(part: Part) -> Any:
    """The same steps inside a box in the Airflow screen, so that they can appear more than once in a DAG."""

    @task_group(group_id=part.name, group_display_name=STEPS[part.name])
    def box() -> None:
        in_order(part.stages, part.day)

    return box()


@task(task_display_name=STEPS["stop_if_check_failed"], retries=0)
def stop_if_check_failed(check_name: str) -> None:
    """The first step of a DAG that must not build on data that is known to be wrong.

    Looks at the newest result of a check for every table. A check without any result stops the DAG too: either it
    never ran, or its name is misspelled, and in both cases nobody knows whether the data is right.
    """
    from src.utils import settings
    from src.utils.postgres import query

    newest = query(
        settings.ops_db(),
        """SELECT DISTINCT ON (table_name) table_name, passed, checked_at FROM ops.data_check
           WHERE check_name = %s ORDER BY table_name, checked_at DESC, id DESC""",
        (check_name,),
    )
    if not newest:
        raise AirflowFailException(f"There is no result of a check called {check_name}")
    if failed := [f"{table} ({at:%Y-%m-%d %H:%M} UTC)" for table, passed, at in newest if not passed]:
        raise AirflowFailException(f"The check {check_name} failed for {', '.join(failed)}. Solve that first")
