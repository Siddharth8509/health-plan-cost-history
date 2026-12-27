"""The lists that say which jobs run, and in which order. That the DAGs follow them is tested in tests/dags."""

from __future__ import annotations

from pathlib import Path

from src.dags.helpers.order import FIRST_LOAD, HR, PLANS, PUBLISHING, RANKING

SOURCE = Path(__file__).parents[3]


def test_every_job_exists() -> None:
    for stages in (HR, PLANS, RANKING, PUBLISHING):
        for stage in stages:
            for job in stage:
                assert (SOURCE / "src" / job.file).is_file(), job.file


def test_the_first_load_plays_until_a_day_and_ends_today() -> None:
    days = [part.day for part in FIRST_LOAD]
    *played, hr, recommendations = days
    assert (hr, recommendations) == (None, None)
    assert played == sorted(played), "time doesn't go back"
    # Only the lists of today go to the application. Those of long ago would replace what people see there.
    assert [part.name for part in FIRST_LOAD if PUBLISHING[0] in part.stages] == ["recommend_today"]


def test_a_replay_tells_a_job_where_to_stop_if_it_can() -> None:
    (bronze,), (first_silver, *_), *_ = PLANS
    assert bronze.arguments("2025-10-15") == ("--until", "2025-10-15")
    assert bronze.arguments(None) == ()
    assert first_silver.arguments("2025-10-15") == (), "it takes what bronze has"
