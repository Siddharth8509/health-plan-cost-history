"""Writes the end of every DAG run to the run log, where Grafana's alert "An update failed" looks."""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)


def _record(context: dict[str, Any], status: str) -> None:
    from src.utils import postgres, run_log, settings

    run = context["dag_run"]
    name = f"{run.dag_id}/{run.run_id}"
    reason = str(context.get("reason") or "") or None if status == "failed" else None
    run_log.close_abandoned(name)
    postgres.execute(
        settings.ops_db(),
        """INSERT INTO ops.job_run
             (pipeline, layer, table_name, job_name, airflow_run_id, code_version, status, started_at, finished_at, message)
           VALUES (%s, 'dag', %s, 'airflow', %s, %s, %s, coalesce(%s, now()), now(), %s)""",
        (
            run.dag_id.removeprefix("dag_"), run.dag_id, name, run_log.code_version(), status, run.start_date, reason,
        ),
    )  # fmt: skip
    log.info("%s recorded as %s", name, status)


def record_success(context: dict[str, Any]) -> None:
    _record(context, "success")


def record_failure(context: dict[str, Any]) -> None:
    _record(context, "failed")


# Every DAG gets these.
RECORD_RUN = {"on_success_callback": record_success, "on_failure_callback": record_failure}
