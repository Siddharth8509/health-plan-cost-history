"""Taking back a delivery that was loaded: what bronze looks like afterwards, and that it can break off anywhere."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from pyspark.sql import SparkSession

from src.sources.plan_feed import job_take_back as job
from src.sources.plan_feed.schema import FILES
from src.utils.object_store import StoredFile

OCTOBER, DECEMBER = datetime(2026, 10, 15), datetime(2027, 12, 20)  # the second one should have been 2026
OPEN = datetime(9999, 12, 31)
COLUMNS = "id string, name string, _valid_from timestamp, _valid_to timestamp, _is_active boolean"


@pytest.mark.spark
def test_bronze_is_as_if_the_delivery_never_came(spark: SparkSession) -> None:
    may = datetime(2026, 5, 1)
    known = [
        ("p1", "first", may, OCTOBER, False),  # corrected in October, and that stays so
        ("p1", "second", OCTOBER, DECEMBER, False),
        ("p1", "third", DECEMBER, OPEN, True),
        ("p2", "withdrawn in October", may, OCTOBER, False),
        ("p3", "new in December", DECEMBER, OPEN, True),
    ]
    found = job.without(spark.createDataFrame(known, COLUMNS), DECEMBER.date()).collect()
    assert sorted(tuple(r) for r in found) == [
        ("p1", "first", may, OCTOBER, False),
        ("p1", "second", OCTOBER, OPEN, True),
        ("p2", "withdrawn in October", may, OCTOBER, False),
    ]


class Platform:
    """Everything that a delivery leaves behind, in memory. `breaks` is the step at which the power goes off."""

    def __init__(self) -> None:
        self.loaded = {f"plan_feed/{day}/2027/{state}/{name}.csv": "abc"
                       for day, state in (("2026-10-15", "AZ"), ("2026-10-15", "TX"), ("2027-12-20", "AZ")) for name in FILES}  # fmt: skip
        self.files = set(self.loaded)
        self.bronze = {"2026-10-15", "2027-12-20"}
        self.steps: list[str] = []
        self.breaks = ""

    def step(self, name: str) -> None:
        if name == self.breaks:
            raise OSError("power cut")
        self.steps.append(name)

    def list_files(self, prefix: str) -> list[StoredFile]:
        return [StoredFile(k, "abc", 1) for k in sorted(self.files) if k.startswith(prefix)]

    def move_away(self, file: StoredFile) -> None:
        self.step("move")
        self.files.remove(file.key)

    def table(self, _spark, _name, states, day) -> int:
        assert states == [("AZ", 2027)]
        self.step("bronze")
        self.bronze.discard(str(day))
        return 1

    def forget_files(self, _db, _sql, params) -> None:
        self.step("forget files")
        self.loaded = {k: v for k, v in self.loaded.items() if k not in params[1]}


@pytest.fixture
def platform(monkeypatch: pytest.MonkeyPatch) -> Platform:
    p = Platform()
    monkeypatch.setattr(job, "loaded_files", lambda: p.loaded)
    monkeypatch.setattr(job.object_store, "list_files", p.list_files)
    monkeypatch.setattr(job, "move_away", p.move_away)
    monkeypatch.setattr(job, "take_back_table", p.table)
    monkeypatch.setattr(job, "stop_while_running", lambda: None)
    monkeypatch.setattr(job, "forget", lambda: p.step("forget bookmarks"))
    monkeypatch.setattr(job, "execute", p.forget_files)
    monkeypatch.setattr(job.settings, "ops_db", lambda: None)
    return p


def test_the_delivery_goes_and_the_others_stay(platform: Platform) -> None:
    assert job.take_back(None, DECEMBER.date()) == len(FILES)
    assert {path.split("/")[1] for path in platform.files} == {"2026-10-15"}
    assert platform.files == set(platform.loaded), "so the right delivery isn't older than anything any more"


def test_the_rest_of_a_half_loaded_delivery_goes_too(platform: Platform) -> None:
    """One file less was loaded. If it stayed, every night would stop at a delivery with one file."""
    del platform.loaded["plan_feed/2027-12-20/2027/AZ/counties.csv"]
    job.take_back(None, DECEMBER.date())
    assert {path.split("/")[1] for path in platform.files} == {"2026-10-15"}


@pytest.mark.parametrize("step", ["move", "bronze", "forget bookmarks", "forget files"])
def test_after_a_crash_the_same_command_finishes_the_work(platform: Platform, step: str) -> None:
    platform.breaks = step
    with pytest.raises(OSError, match="power cut"):
        job.take_back(None, DECEMBER.date())
    platform.breaks = ""
    job.take_back(None, DECEMBER.date())
    assert platform.bronze == {"2026-10-15"}
    assert platform.files == set(platform.loaded)
    # Otherwise silver and gold would never hear that bronze changed
    assert platform.steps.index("forget bookmarks") > platform.steps.index("bronze")


@pytest.mark.parametrize(
    ("day", "message"),
    [
        (date(2026, 10, 15), "Only the newest delivery can be taken back. AZ 2027 has one of 2027-12-20"),
        (date(2026, 12, 20), "No delivery of 2026-12-20 was loaded"),
    ],
)
def test_nothing_happens_to_a_delivery_that_others_were_built_on(
    platform: Platform, day: date, message: str
) -> None:
    with pytest.raises(RuntimeError, match=message):
        job.take_back(None, day)
    assert platform.steps == []
