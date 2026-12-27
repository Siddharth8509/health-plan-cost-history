"""What is written down about a job, besides its rows: which code it was, and that it was killed."""

from __future__ import annotations

import re
from contextlib import nullcontext

import psycopg2.extras
import pytest

from src.utils import dbt_runner, run_log


@pytest.mark.parametrize(
    ("built_in", "written"),
    [("a1b2c3d", "a1b2c3d"), ("", "unknown"), (None, "unknown")],
    ids=["an image", "an image without a version", "no image"],
)
def test_every_row_says_which_code_wrote_it(monkeypatch, built_in: str | None, written: str) -> None:
    started, results = [], []
    if built_in is None:
        monkeypatch.delenv("CODE_VERSION", raising=False)
    else:
        monkeypatch.setenv("CODE_VERSION", built_in)
    monkeypatch.setattr(run_log.settings, "ops_db", lambda: None)
    monkeypatch.setattr(run_log, "query", lambda _db, sql, values: (started.append((sql, values)), [(1,)])[1])
    monkeypatch.setattr(run_log, "execute", lambda *_: None)
    with run_log.job_run("hr_history", "gold", "employee", "job_gold_hr"):
        pass

    # The same for every model and test of dbt
    monkeypatch.setattr(dbt_runner, "connection", lambda _db: nullcontext(FakeConnection()))
    monkeypatch.setattr(
        psycopg2.extras, "execute_values", lambda _cur, sql, rows: results.append((sql, rows[0]))
    )
    dbt_runner.save([("abc", "model.shop.mrt_costs", "model", "mrt_costs", "success", 1.5, None, None)])

    for sql, values in started + results:
        columns = re.search(r"\((.+?)\)", sql, re.DOTALL)[1].replace(" ", "").replace("\n", "").split(",")
        assert dict(zip(columns, values, strict=False))["code_version"] == written


class FakeConnection:
    def cursor(self) -> nullcontext:
        return nullcontext()


@pytest.fixture
def written(monkeypatch) -> list[tuple]:
    """What a job writes at its end: status, read, inserted, updated, deleted, rejected, message, number of the row."""
    rows: list[tuple] = []
    monkeypatch.setattr(run_log.settings, "ops_db", lambda: None)
    monkeypatch.setattr(run_log, "query", lambda *_: [(7,)])
    monkeypatch.setattr(run_log, "execute", lambda _db, _sql, values: rows.append(values))
    return rows


def test_a_job_that_fails_says_why_and_how_far_it_came_and_the_error_goes_on(written: list[tuple]) -> None:
    java = "disk full\n\tat org.apache.Files.write(Files.java:1)\nCaused by: quota\n\t... 12 more"

    def job() -> None:
        with run_log.job_run("hr_history", "gold", "employee", "job_gold_hr") as counts:
            counts.read, counts.inserted, counts.message = 5, 3, "all is well"
            raise OSError(java)

    with pytest.raises(OSError, match="disk full"):
        job()
    assert written == [("failed", 5, 3, 0, 0, 0, "OSError: disk full\nCaused by: quota", 7)]


def test_a_job_that_is_stopped_from_outside_is_written_down_as_failed_too(written: list[tuple]) -> None:
    with pytest.raises(KeyboardInterrupt), run_log.job_run("hr_history", "gold", "employee", "job_gold_hr"):
        raise KeyboardInterrupt
    assert [row[0] for row in written] == ["failed"]


def test_an_endless_message_is_cut_off(written: list[tuple]) -> None:
    with pytest.raises(ValueError, match="x"), run_log.job_run("hr_history", "gold", "x", "job_gold_hr"):
        raise ValueError("x" * 5_000)
    assert len(written[0][6]) == 2_000


@pytest.mark.parametrize(("skipped", "status"), [(False, "success"), (True, "skipped")])
def test_a_job_that_ends_well_leaves_its_counts(written: list[tuple], skipped: bool, status: str) -> None:
    with run_log.job_run("hr_history", "gold", "employee", "job_gold_hr") as counts:
        counts.read, counts.skipped, counts.message = 5, skipped, "nothing new"
    assert written == [(status, 5, 0, 0, 0, 0, "nothing new", 7)]
