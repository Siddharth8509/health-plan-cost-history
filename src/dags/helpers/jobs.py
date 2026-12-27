"""How Airflow starts work: one container per task, removed when it is done.

Airflow itself does nothing heavy. On AWS the same tasks would start Glue jobs, on Kubernetes pods.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import timedelta
from typing import Any

from airflow.providers.docker.operators.docker import DockerOperator
from airflow.sdk import Asset, task
from airflow.sdk.definitions.retry_policy import RetryDecision, RetryPolicy
from airflow.sdk.exceptions import AirflowSkipException
from docker.errors import APIError  # ty: ignore[import-not-found]  (only in the Airflow image)

from src.dags.helpers.assets import HR_GOLD, PLAN_GOLD
from src.dags.helpers.names import STEPS
from src.utils.refusal import EXIT_CODE

log = logging.getLogger(__name__)
JOB = "benefits-lakehouse.job"  # the label of every job's container
# Settings travel as private environment, so Airflow never shows or stores them. A job gets only what it needs: nobody can
# steal a password from a container that doesn't have it. The test of the DAGs lists who gets which password.
RUN_LOG = ("OPS_DB_HOST", "OPS_DB_PORT", "OPS_DB_PASSWORD")
LAKE = (
    "S3_ENDPOINT",
    "S3_REGION",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "LANDING_BUCKET",
    "CATALOG_URI",
)
HR_DATABASE = ("SOURCE_DB_HOST", "SOURCE_DB_PORT", "SOURCE_DB_NAME")
MORE_FOR = {
    "quality/job_compare_source.py": (*HR_DATABASE, "CAPTURE_DB_PASSWORD", "PII_HASH_KEY"),
    "pipelines/recommendations/job_publish_recommendations.py": (*HR_DATABASE, "PUBLISHER_DB_PASSWORD"),
}


class NotAfterRefusal(RetryPolicy):
    """A database that didn't answer deserves a second try. A delivery that was refused stays refused: trying again
    only makes the message come minutes later, and three times."""

    def evaluate(
        self, exception: BaseException, try_number: int, max_tries: int, context: Any = None
    ) -> RetryDecision:
        # How DockerOperator tells with which number a job ended
        if f"'StatusCode': {EXIT_CODE}" in str(exception):
            return RetryDecision.fail("The job refused the data. The same data would be refused again")
        return RetryDecision.default()


# What every job gets, unless a DAG says otherwise
USUALLY = {
    "execution_timeout": timedelta(minutes=45),
    "retry_policy": NotAfterRefusal(),
    "retries": 2,
    "retry_delay": timedelta(minutes=1),
    "retry_exponential_backoff": True,
    "max_retry_delay": timedelta(minutes=10),
}


def stop_lost_jobs(context: dict[str, Any]) -> None:
    """Runs before every job and removes any other job of this platform, because Airflow has lost it.

    When the scheduler is killed, the container it started runs on. The next scheduler knows nothing of it and starts the
    step again: twice 5 GB, and two jobs that write to the same table. The pool "spark" has one slot, so a container that
    is still there can only be such a lost one. With a second slot, jobs would stop each other.
    """
    from src.utils import run_log

    job = context["task"]
    # Only in our own network: a second platform on this computer, such as the one of the tests, has another.
    # Also those that have ended: they would stay forever, with the passwords in their settings.
    for lost in job.cli.containers(all=True, filters={"label": JOB, "network": job.network_mode}):
        log.warning("Removing a job that Airflow had lost: %s, %s", lost["Labels"][JOB], lost["Status"])
        try:
            job.cli.remove_container(lost["Id"], force=True)
        except APIError as error:
            if error.status_code not in (404, 409):  # it ended by itself, and is gone or just being removed
                raise
    run_log.close_abandoned()  # nobody is at work now, whatever the run log says


def _container(
    task_id: str, image: str, command: list[str], memory: str, wanted: tuple[str, ...], **options: Any
) -> DockerOperator:
    return DockerOperator(
        task_id=task_id,
        task_display_name=STEPS[task_id],
        image=image,
        command=command,
        docker_url=os.environ.get("DOCKER_HOST", "tcp://docker-proxy:2375"),
        network_mode=os.environ.get("JOB_NETWORK", "benefits-lakehouse"),
        environment={"AIRFLOW_RUN_ID": "{{ dag.dag_id }}/{{ run_id }}"},
        private_environment={name: os.environ[name] for name in wanted if name in os.environ},
        labels={JOB: task_id},
        auto_remove="force",
        mount_tmp_dir=False,
        mem_limit=memory,
        pool="spark",  # one heavy container at a time, so the laptop stays usable
        pre_execute=stop_lost_jobs,
        **{**USUALLY, **options},
    )


def spark_job(task_id: str, file: str, *arguments: str, **options: Any) -> DockerOperator:
    """Runs src/<file> with spark-submit. Its last log line, for example {"changed": 12}, is the task's result."""
    wanted = (*LAKE, *RUN_LOG, *MORE_FOR.get(file, ()))
    command = [f"src/{file}", *arguments]
    return _container(task_id, "benefits-lakehouse/spark:local", command, "5g", wanted, **options)


def dbt_job(task_id: str, *arguments: str, **options: Any) -> DockerOperator:
    wanted = ("TRINO_HOST", "TRINO_PORT", *RUN_LOG)
    return _container(task_id, "benefits-lakehouse/dbt:local", list(arguments), "768m", wanted, **options)


def rows_changed(results: list[str | None]) -> int:
    """Adds up what the jobs reported. A result we can't read counts as a change: one run too many does no harm."""
    total = 0
    for result in results:
        try:
            total += int(json.loads(result or "")["changed"])
        except (ValueError, KeyError, TypeError):
            total += 1
    return total


def announce(asset: Asset, results: list[Any], task_id: str = "announce") -> Any:
    """Tells Airflow that a data set changed, which starts the DAGs that depend on it. Skipped if nothing did.

    What the jobs report is not enough. A job that fails after it has written its rows finds nothing left to do
    in the second attempt, and reports 0. So this also compares how far gold is with what was announced before.
    """
    pipeline = {HR_GOLD.name: "hr_history", PLAN_GOLD.name: "plan_feed"}[asset.name]

    @task(
        task_id=task_id,
        task_display_name=STEPS["announce"],
        outlets=[asset],
        retries=2,
        retry_delay=timedelta(seconds=30),
    )
    def tell(outcomes: list[str | None], ti: Any = None) -> int:
        from src.utils import run_log

        news, reported = run_log.unannounced(pipeline), rows_changed(outcomes)
        # An earlier attempt may have noted the news as told and failed before Airflow heard of it.
        if not news and not reported and ti.try_number == 1:
            raise AirflowSkipException("Nothing changed, so nothing has to follow")
        run_log.note_announced(pipeline, news)
        return reported

    return tell(results)


@task.short_circuit(
    task_display_name=STEPS["history_is_loaded"], retries=2, retry_delay=timedelta(seconds=30)
)
def history_is_loaded() -> bool:
    """Until the first history load has finished, the scheduled DAGs have nothing to work on."""
    from src.utils.run_log import get_state

    return get_state("history_loaded") is not None
