"""Building the plan tables again: which bookmarks go back, and when it must not start."""

from __future__ import annotations

import subprocess
import sys

import pytest

from src.sources.plan_feed import rebuild


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> dict[str, list]:
    seen: dict[str, list] = {"running": [], "statements": []}
    monkeypatch.setattr(rebuild, "query", lambda _db, _sql, _params: seen["running"])
    monkeypatch.setattr(rebuild, "execute", lambda _db, sql, params: seen["statements"].append((sql, params)))
    monkeypatch.setattr(rebuild.settings, "ops_db", lambda: None)
    return seen


def test_it_needs_no_spark() -> None:
    """It runs in the small image, which has none."""
    code = "import sys, src.sources.plan_feed.rebuild; sys.exit('pyspark' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_the_tables_are_read_again_and_the_news_is_told_again(database) -> None:
    rebuild.forget()
    [(sql, (pipeline, layers))] = database["statements"]
    assert "UPDATE ops.watermark" in sql
    assert pipeline == "plan_feed"
    # Without "announced" the recommendations might never hear that a price was repaired. And without "check" nothing
    # would notice that the tables haven't passed it since they were built again.
    assert set(layers) == {"silver", "check", "gold", "announced"}


def test_nothing_happens_while_a_job_is_running(database) -> None:
    database["running"] = [("job_silver_plans",), ("job_silver_plan_pricing",)]
    with pytest.raises(SystemExit, match="job_silver_plans, job_silver_plan_pricing"):
        rebuild.forget()
    assert database["statements"] == []
