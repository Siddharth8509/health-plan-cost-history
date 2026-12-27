"""What the run log keeps of a dbt run. The shapes come from real dbt 1.12 result files."""

from __future__ import annotations

import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from src.utils import dbt_runner
from src.utils.dbt_runner import built_reports, main, read_results, to_rows
from src.utils.run_log import Counts

BUILD = {
    "metadata": {"invocation_id": "abc"},
    "results": [
        {"unique_id": "model.shop.stg_employee", "status": "success", "execution_time": 1.5, "message": "CREATE VIEW", "failures": None},
        {"unique_id": "test.shop.unique_employee.1f2e", "status": "fail", "execution_time": 0.2, "message": "Got 3 results", "failures": 3},
        {"unique_id": "unit_test.shop.int_months.ut_late", "status": "pass", "execution_time": 0.4, "message": None, "failures": 0},
    ],
}  # fmt: skip
FRESHNESS = {
    "metadata": {"invocation_id": "def"},
    "results": [
        {"unique_id": "source.shop.gold.employee", "status": "warn", "execution_time": 0.1},
        {"unique_id": "source.shop.gold.employer", "status": "runtime error", "error": "no such table"},
    ],
}


def test_every_kind_of_result_becomes_a_row(tmp_path: Path) -> None:
    (tmp_path / "run_results.json").write_text(json.dumps(BUILD))
    rows = to_rows(*read_results(tmp_path))
    assert [(r[2], r[3], r[4], r[6]) for r in rows] == [
        ("model", "stg_employee", "success", None),
        ("test", "unique_employee", "fail", 3),
        ("unit_test", "ut_late", "pass", 0),
    ]
    assert {r[0] for r in rows} == {"abc"}


def test_freshness_is_read_from_its_own_file(tmp_path: Path) -> None:
    (tmp_path / "run_results.json").write_text(json.dumps(BUILD))
    (tmp_path / "sources.json").write_text(json.dumps(FRESHNESS))
    os.utime(tmp_path / "run_results.json", (1, 1))  # the older of the two
    rows = to_rows(*read_results(tmp_path))
    assert [(r[2], r[3], r[4]) for r in rows] == [
        ("freshness", "gold.employee", "warn"),
        ("freshness", "gold.employer", "runtime error"),
    ]
    assert rows[1][7] == "no such table"


def test_a_run_that_never_started_has_no_results(tmp_path: Path) -> None:
    assert to_rows(*read_results(tmp_path)) == []


def test_only_reports_that_were_built_are_published() -> None:
    def row(name: str, status: str) -> tuple:
        return ("abc", f"model.shop.{name}", "model", name, status, 1.0, None, None)

    rows = [row("stg_employee", "success"), row("mrt_costs", "success"), row("mrt_people", "skipped")]
    assert built_reports(rows) == ["mrt_costs"]


@pytest.fixture
def run_dbt(monkeypatch, tmp_path: Path):
    """Runs our program with a dbt that only leaves a result file behind. Says what was asked and what was published."""

    def run(command: str, file: str, results: list[dict], success: bool) -> SimpleNamespace:
        seen = SimpleNamespace(asked=[], published=[], error=None)

        class Dbt:
            def invoke(self, arguments):
                seen.asked = arguments
                Path("target").mkdir()
                content = {"metadata": {"invocation_id": "abc"}, "results": results}
                Path("target", file).write_text(json.dumps(content))
                return SimpleNamespace(success=success, exception=None)

        monkeypatch.setitem(sys.modules, "dbt.cli.main", SimpleNamespace(dbtRunner=Dbt))
        monkeypatch.setattr(dbt_runner, "publish", seen.published.extend)
        try:
            assert main([command]) == 0
        except RuntimeError as error:
            seen.error = str(error)
        return seen

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dbt_runner, "job_run", lambda *_: nullcontext(Counts()))
    monkeypatch.setattr(dbt_runner, "save", lambda _rows: None)
    return run


@pytest.mark.parametrize("passed", [True, False])
def test_a_report_with_a_failed_test_is_not_published(run_dbt, passed: bool) -> None:
    """dbt has already replaced its own copy when a test fails. The copy people read must stay as it was."""
    results = [
        {"unique_id": "model.shop.mrt_costs", "status": "success"},
        {"unique_id": "test.shop.costs_add_up.1f2e", "status": "pass" if passed else "fail"},
    ]
    seen = run_dbt("build", "run_results.json", results, success=passed)
    assert seen.published == (["mrt_costs"] if passed else [])
    assert seen.error == (None if passed else "dbt build failed: costs_add_up")


def test_a_test_that_only_warns_does_not_hold_back_the_reports(run_dbt) -> None:
    results = [
        {"unique_id": "model.shop.mrt_costs", "status": "success"},
        {"unique_id": "test.shop.nobody_has_two_plans.1f2e", "status": "warn", "failures": 3},
    ]
    seen = run_dbt("build", "run_results.json", results, success=True)
    assert seen.published == ["mrt_costs"]
    assert seen.error is None


def test_old_plans_warn_and_old_hr_data_stops(run_dbt, tmp_path: Path) -> None:
    plans = {"unique_id": "source.shop.gold.medical_plans", "status": "warn", "execution_time": 0.1}
    seen = run_dbt("freshness", "sources.json", [plans], success=True)
    assert seen.asked == ["source", "freshness"]
    assert seen.error is None

    (tmp_path / "target/sources.json").unlink()
    (tmp_path / "target").rmdir()
    people = {"unique_id": "source.shop.silver.employee", "status": "error", "execution_time": 0.1}
    seen = run_dbt("freshness", "sources.json", [plans, people], success=False)
    assert seen.error == "dbt freshness failed: silver.employee"


def test_only_old_hr_data_may_stop_the_reports() -> None:
    """dbt takes over the limit of the whole source when a table says nothing. So the tables that must never stop the
    reports have to say so themselves."""
    file = Path(dbt_runner.__file__).parents[2] / "dbt/models/staging/_sources.yml"
    stops, only_warns = set(), set()
    for source in yaml.safe_load(file.read_text("utf-8"))["sources"]:
        limits = source.get("config", {}).get("freshness")
        for table in source["tables"] if limits else []:
            limit = {**limits, **table.get("config", {}).get("freshness", {})}
            assert limit["warn_after"], table["name"]
            (stops if limit["error_after"] else only_warns).add(table["name"])
    assert only_warns == {"medical_plans", "plan_pricing_zip", "plan_recommendations"}
    assert {"onboarding_period", "benefit", "employee", "employer"} <= stops
