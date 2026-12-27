"""The run log on a real Postgres: what happens to the row of a job that was killed."""

from __future__ import annotations

import os

import pytest

from src.utils import settings
from src.utils.postgres import query
from src.utils.run_log import close_abandoned, job_run

pytestmark = pytest.mark.integration


def rows(like: str) -> dict[str, tuple]:
    found = query(
        settings.ops_db(),
        "SELECT table_name, status, message, finished_at IS NOT NULL, code_version FROM ops.job_run WHERE airflow_run_id LIKE %s OR table_name LIKE %s",
        (like, like),
    )
    return {name: tuple(rest) for name, *rest in found}


def test_a_killed_job_does_not_run_forever_in_the_log(monkeypatch):
    """The end of a DAG run closes the steps of that run. A job that starts closes all, except what a person started."""
    if os.environ.get("TEST_PLATFORM") != "yes":
        pytest.exit("This test changes the run log. Start it with scripts/integration.ps1.")
    monkeypatch.setenv("CODE_VERSION", "a1b2c3d")
    killed = []  # Python would end a job that nobody holds on to
    for name, run in {"killed_1": "dag_x/1", "killed_2": "dag_x/2", "by_hand": None}.items():
        if run:
            monkeypatch.setenv("AIRFLOW_RUN_ID", run)
        else:
            monkeypatch.delenv("AIRFLOW_RUN_ID", raising=False)
        killed.append(job_run("quality", "check", name, "test"))
        killed[-1].__enter__()  # and never the other half
    monkeypatch.setenv("AIRFLOW_RUN_ID", "dag_x/2")
    with job_run("quality", "check", "finished", "test"):
        pass

    busy = ("running", None, False, "a1b2c3d")
    done = ("success", None, True, "a1b2c3d")
    closed = ("failed", "Stopped without a report", True, "a1b2c3d")
    close_abandoned("dag_x/1")
    assert rows("dag_x/%") == {"killed_1": closed, "killed_2": busy, "finished": done}
    close_abandoned()
    assert rows("dag_x/%") == {"killed_1": closed, "killed_2": closed, "finished": done}
    assert rows("by_hand") == {"by_hand": busy}
