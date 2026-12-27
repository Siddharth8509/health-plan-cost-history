"""Which deliveries are loaded, which are refused, and what a new one does to the one before."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any

import pytest
from pyspark.sql import SparkSession

from src.sources.plan_feed import delivery as rules
from src.sources.plan_feed import job_bronze_plan_feed as job
from src.sources.plan_feed.delivery import Delivery, deliveries
from src.sources.plan_feed.schema import FILES
from src.utils.object_store import StoredFile
from src.utils.run_log import Counts
from tests.sources.plan_feed.vendor_files import delivery, text

OCTOBER, JUNE, JULY = date(2025, 10, 15), date(2026, 6, 1), date(2026, 7, 1)


def stored(*keys: str) -> list[Delivery]:
    return deliveries(StoredFile(key=k, etag="abc", size=1) for k in keys)


# ---------------------------------------------------------------------- what is new?
def test_deliveries_come_oldest_first_and_only_once():
    keys = [f"plan_feed/{day}/2026/AZ/plans.csv" for day in ("2026-06-01", "2025-10-15", "2026-10-15")]
    files, loaded = stored(*keys), {keys[1]: "abc"}
    assert list(job.new_deliveries(files, loaded, None)) == [date(2026, 6, 1), date(2026, 10, 15)]
    assert list(job.new_deliveries(files, loaded, date(2026, 9, 30))) == [date(2026, 6, 1)]


def test_a_loaded_file_with_other_content_stops_the_load():
    path = "plan_feed/2026-06-01/2026/AZ/plans.csv"
    with pytest.raises(
        RuntimeError, match=r"2026/AZ/plans\.csv was loaded before, and now has other content"
    ):
        job.new_deliveries(stored(path), {path: "the checksum of then"}, None)


# ---------------------------------------------------------------------- may it be loaded?
class Landing:
    """The landing zone in memory, with what the job writes down about it."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.checks: list[tuple] = []
        self.failed: list[str] = []

    def add(self, day: date, content: dict[str, bytes], state: str = "AZ") -> dict[str, str]:
        """Stores a delivery. Returns what the job remembers of it once it is loaded."""
        paths = {f"plan_feed/{day}/2026/{state}/{name}.csv": body for name, body in content.items()}
        self.files |= paths
        return dict.fromkeys(paths, "abc")

    def check(self, day: date, loaded: dict[str, str]) -> None:
        job.check_day(day, stored(*self.files), loaded)

    @contextmanager
    def job_run(self, *_: str) -> Iterator[Counts]:
        try:
            yield Counts()
        except RuntimeError as error:
            self.failed.append(str(error))
            raise


@pytest.fixture
def landing(monkeypatch: pytest.MonkeyPatch) -> Landing:
    kept, state = Landing(), {}
    monkeypatch.setattr(rules.object_store, "get", lambda key: kept.files[key])
    monkeypatch.setattr(rules, "set_state", state.__setitem__)
    monkeypatch.setattr(rules, "get_state", state.get)
    monkeypatch.setattr(job, "job_run", kept.job_run)
    monkeypatch.setattr(job, "business_today", lambda: date(2026, 12, 22))
    monkeypatch.setattr(job, "record_check", lambda *a, details: kept.checks.append((*a, details)))
    return kept


def test_a_complete_delivery_may_be_loaded_and_leaves_a_record(landing):
    loaded = landing.add(OCTOBER, delivery())
    landing.add(JUNE, delivery(9))
    landing.check(JUNE, loaded)
    ((name, table, checked, failed, details),) = landing.checks
    assert (name, table, checked, failed) == ("delivery_complete", "plan_files", 1, 0)
    assert details["AZ 2026"]["look_at"] == ["plans: withdrawn P09"]


def test_one_bad_state_stops_the_whole_day(landing):
    landing.add(JUNE, delivery())
    landing.add(JUNE, {"plans": delivery()["plans"]}, state="TX")
    with pytest.raises(RuntimeError, match="TX 2026: files missing: counties, issuers"):
        landing.check(JUNE, {})
    assert [check[:4] for check in landing.checks] == [("delivery_complete", "plan_files", 2, 1)]
    assert "nothing of it was loaded" in landing.failed[0]


def test_a_large_loss_stops_the_load_until_somebody_accepts_it(landing):
    loaded = landing.add(OCTOBER, delivery(10))
    landing.add(JUNE, delivery(6))
    with pytest.raises(RuntimeError, match="4 of 10 plans"):
        landing.check(JUNE, loaded)
    rules.accept_loss(JUNE, "AZ", 2026, "Robin", ["4 of 10 plans"])
    landing.check(JUNE, loaded)
    assert landing.checks[-1][3] == 0
    assert landing.checks[-1][4]["AZ 2026"]["accepted"]["by"] == "Robin"


def test_an_older_delivery_is_refused_after_a_newer_one(landing):
    loaded = landing.add(JULY, delivery())
    landing.add(JUNE, delivery())
    landing.add(JUNE, delivery(), state="TX")
    with pytest.raises(RuntimeError) as refused:
        landing.check(JUNE, loaded)
    assert "AZ 2026: older than the delivery of 2026-07-01, which is already loaded" in str(refused.value)
    assert "TX" not in str(refused.value)


def test_a_delivery_with_a_wrong_year_is_refused(landing):
    """It would be the newest one until next December, and shut out every correction."""
    loaded = landing.add(OCTOBER, delivery())
    landing.add(date(2027, 12, 20), delivery())
    with pytest.raises(RuntimeError, match="AZ 2026: dated 2027-12-20, and today is 2026-12-22"):
        landing.check(date(2027, 12, 20), loaded)


def test_the_rest_of_a_half_loaded_delivery_is_no_problem(landing):
    everything = landing.add(JUNE, delivery())
    half = dict(list(everything.items())[:4])
    landing.check(JUNE, half)
    assert landing.checks[-1][3] == 0
    left = job.new_deliveries(stored(*landing.files), half, None)
    assert sum(map(len, left[JUNE].values())) == len(FILES) - 4


def test_a_state_that_was_loaded_before_is_not_judged_again(landing):
    # Arizona lost four plans, somebody accepted that, and it was loaded. Texas follows a day later in the same folder.
    before = landing.add(OCTOBER, delivery(10))
    arizona = landing.add(JUNE, delivery(6))
    landing.add(JUNE, delivery(), state="TX")
    landing.check(JUNE, {**before, **arizona})
    assert set(landing.checks[-1][4]) == {"delivered", "TX 2026"}


# ---------------------------------------------------------------------- lines and versions
@pytest.mark.spark
def test_unusable_lines_are_refused_and_reported(
    spark: SparkSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = {}
    monkeypatch.setattr(
        job, "record_rejected", lambda _p, _t, reason, count, example: refused.update({reason: count})
    )
    moment = datetime(2026, 1, 1)
    rows = spark.createDataFrame(
        [("AZ", 2026, "p1", "r1", "300", "a.csv", moment), ("AZ", 2026, "p1", "r1", "300", "a.csv", moment),
         ("AZ", 2026, "p1", "r2", "300", "a.csv", moment), ("AZ", 2026, None, "r1", "300", "a.csv", moment),
         ("TX", 2026, "p1", "r1", "300", "b.csv", moment),
         # Two prices for one plan and area, and once a price and an empty value.
         ("TX", 2026, "p2", "r1", "300", "b.csv", moment), ("TX", 2026, "p2", "r1", "310", "b.csv", moment),
         ("TX", 2026, "p3", "r1", "300", "b.csv", moment), ("TX", 2026, "p3", "r1", None, "b.csv", moment)],
        "state string, year int, plan_id string, rating_area_id string, age_40 string, _source_file string, _valid_from timestamp",
    )  # fmt: skip
    valid, count = job.keep_valid(rows, "pricings")
    assert sorted((r.state, r.plan_id, r.rating_area_id) for r in valid.collect()) == [
        ("AZ", "p1", "r1"), ("AZ", "p1", "r2"), ("TX", "p1", "r1"),
    ]  # fmt: skip
    assert count == 6
    assert refused == {
        "no key": 1,
        "same line twice in one file": 1,
        "different lines for the same key": 4,
    }


@pytest.mark.spark
def test_both_sides_refuse_the_same_lines(spark: SparkSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """The rules look at a delivery in Python and the job loads it with Spark. They have to agree."""
    monkeypatch.setattr(job, "record_rejected", lambda *_: None)
    lines: list[dict[str, Any]] = [
        {"id": "1", "name": "one"}, {"id": "1", "name": "one"}, {"id": "2", "name": "two"},
        {"id": "3", "name": "three"}, {"id": "3", "name": "drei"}, {"id": "", "name": "nobody"},
    ]  # fmt: skip
    report = rules.Report()
    in_python = rules.usable_lines(
        "issuers", rules.lines_of("issuers", text("issuers", lines), report), report
    )
    names = ("state", "year", *FILES["issuers"], "_source_file")
    values = [("AZ", 2026, *(line.get(c) or None for c in FILES["issuers"]), "a.csv") for line in lines]
    schema = ", ".join(f"{n} {'int' if n == 'year' else 'string'}" for n in names)
    in_spark, _ = job.keep_valid(spark.createDataFrame(values, schema), "issuers")
    assert (
        sorted(r["id"] for r in in_spark.collect()) == sorted(line["id"] for line in in_python) == ["1", "2"]
    )


@pytest.mark.spark
def test_a_new_delivery_closes_older_ones_and_replaces_its_own_first_attempt(spark: SparkSession) -> None:
    open_end = datetime(9999, 12, 31)
    may, june = datetime(2026, 5, 1), datetime(2026, 6, 1)
    schema = "id string, name string, _valid_from timestamp, _valid_to timestamp, _is_active boolean"
    known = spark.createDataFrame(
        [("p1", "old", may, june, False),  # closed by the attempt of 1 June that stopped halfway
         ("p2", "old", may, open_end, True),
         ("p1", "new", june, open_end, True), ("p9", "should not be there", june, open_end, True)],
        schema,
    )  # fmt: skip
    rows = spark.createDataFrame([("p1", "new", june, open_end, True)], schema)
    found = sorted(tuple(r) for r in job.all_versions(known, rows, JUNE).collect())
    assert found == [
        ("p1", "new", june, open_end, True),
        ("p1", "old", may, june, False),
        ("p2", "old", may, june, False),
    ]
