"""The integration tests run the real jobs on a real, small platform: Postgres, object storage and catalog.

`scripts/integration.ps1` starts that platform empty, runs these tests once and removes it. The tests of a file
build on each other, in order, because that is how the platform is used: load the history, then live with it.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from src.dags.helpers.order import FIRST_LOAD, HR, PLANS, PUBLISHING, RANKING, Stages
from src.sources.hr import load_history
from src.sources.hr.capture.service import SLOT, Capture
from src.utils import settings
from src.utils import spark as spark_utils
from src.utils.postgres import execute, query
from src.utils.run_log import get_state


class Platform:
    """What a person or Airflow would do with the platform, as functions."""

    # ------------------------------------------------------------------ jobs
    def job(self, module: str, *arguments: str) -> int:
        """Runs one job like Airflow does. Returns the number of changed rows it reports in its last line."""
        printed, before = io.StringIO(), sys.argv
        sys.argv = [module, *arguments]
        try:
            with contextlib.redirect_stdout(printed):
                importlib.import_module(module).main()
        finally:
            sys.argv = before
        return json.loads(printed.getvalue().splitlines()[-1])["changed"]

    def run(self, stages: Stages, day: str | None = None) -> int:
        """A whole pipeline, in the order of the DAGs. `day` is where a replay stops."""
        jobs = [job for stage in stages for job in stage]
        return sum(
            self.job("src." + job.file.removesuffix(".py").replace("/", "."), *job.arguments(day))
            for job in jobs
        )

    def history(self) -> int:
        """Pipeline 1: files -> bronze -> silver -> check -> gold."""
        return self.run(HR)

    def plans(self) -> int:
        """The vendor half of pipeline 2: files -> bronze -> silver -> check -> expected cost -> catalogue."""
        return self.run(PLANS)

    def recommendations(self) -> int:
        """The other half: ranking -> the application's database."""
        return self.run(RANKING + PUBLISHING)

    def compare(self) -> None:
        """Every row and column of gold against the HR database. Raises when anything differs."""
        self.job("src.quality.job_compare_source")

    # ------------------------------------------------------------------ data
    def hr(self, sql: str, params: Any = None) -> None:
        """One transaction in the HR application."""
        execute(settings.source_db("hr_admin"), sql, params)

    def ask_hr(self, sql: str, params: Any = None) -> list[tuple]:
        return query(settings.source_db("hr_admin"), sql, params)

    def ask_log(self, sql: str, params: Any = None) -> list[tuple]:
        return query(settings.ops_db(), sql, params)

    def lake(self, sql: str) -> list[Any]:
        return spark_utils.session("test").sql(sql).collect()

    def capture(self, changes: int, capture: Capture | None = None) -> int:
        """Runs the capture service until it has stored this many changes. Returns how many it stored."""
        deadline = time.monotonic() + 60
        while self.ask_hr("SELECT 1 FROM pg_replication_slots WHERE slot_name = %s AND active", (SLOT,)):
            assert time.monotonic() < deadline, "somebody else is still reading the change log"
            time.sleep(0.2)
        service = capture or Capture(flush_seconds=0.2)
        service.run(until=lambda: service.events_total >= changes or time.monotonic() > deadline)
        return service.events_total

    def employee(self, number: int) -> str:
        """The id of an employee who works there today. Every test takes another one."""
        return self.ask_hr(
            """SELECT e.id FROM app.employee e JOIN app.employer r ON r.id = e.employer_id
               WHERE e.termination_date IS NULL AND NOT r.is_demo ORDER BY e.id LIMIT 1 OFFSET %s""",
            (number,),
        )[0][0]

    def versions(self, table: str, key: str) -> list[Any]:
        """The history of one record in silver, oldest first."""
        return self.lake(f"SELECT * FROM lakehouse.silver.`{table}` WHERE id = '{key}' ORDER BY _change_seq")


@pytest.fixture(scope="session")
def platform() -> Platform:
    """The test platform after the first load: 90 employees, three plan deliveries.

    It starts empty and follows the order of `dag_load_history`, because only there a job notices that it relies on
    something another one makes. The steps of dbt are left out.
    """
    if os.environ.get("TEST_PLATFORM") != "yes":
        pytest.exit(
            "These tests change data. Start them with scripts/integration.ps1 (run.cmd test integration)."
        )
    if get_state("source_loaded"):
        pytest.exit("This platform already holds data. The tests only work on an empty one.")
    load_history.prepare(Path("data/test/excel"))
    p = Platform()
    for part in FIRST_LOAD:
        p.run(part.stages, part.day)
    return p
