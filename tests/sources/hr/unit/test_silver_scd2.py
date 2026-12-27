"""The rules of the version history, one test per rule."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime

import pytest
from pyspark.sql import DataFrame, SparkSession

from src.sources.hr import job_silver_hr_scd2 as job
from src.sources.hr.capture.files import change_seq, place
from src.sources.hr.job_silver_hr_scd2 import build_versions
from src.utils.merge import sync
from src.utils.run_log import Counts

pytestmark = pytest.mark.spark
EVENT = (
    "id string, title string, salary int, updated_at string, Op string, dms_timestamp timestamp, "
    "dms_change_seq string, dms_stream_position string, _source_file string, _batch_id bigint, "
    "_loaded_at timestamp, _airflow_run_id string"
)
OPEN = datetime(9999, 12, 31)
COMPARE = ["_row_hash", "_valid_from", "_valid_to", "_is_active", "_is_deleted"]


def day(number: int) -> datetime:
    return datetime(2026, 1, number)


def event(
    op: str, when: int, title: str = "Analyst", *, seq: int | None = None, batch: int = 1, key: str = "e1"
) -> tuple:
    number = f"{when if seq is None else seq:030d}"
    return (
        key,
        title,
        100,
        f"saved {when}",
        op,
        day(when),
        number,
        number[:20],
        f"file{batch}",
        batch,
        day(when),
        None,
    )


def events(spark: SparkSession, *rows: tuple) -> DataFrame:
    return spark.createDataFrame(list(rows), EVENT)


def timeline(df: DataFrame, key: str = "e1") -> list[tuple]:
    rows = df.where(f"id = '{key}'").orderBy("_change_seq").collect()
    return [(r.title, r._valid_from, r._valid_to, r._is_active, r._is_deleted) for r in rows]


def test_a_version_lasts_until_the_next_one_starts(spark: SparkSession) -> None:
    df = build_versions(events(spark, event("I", 1), event("U", 5, "Manager")), ["id"])
    assert timeline(df) == [
        ("Analyst", day(1), day(5), False, False),
        ("Manager", day(5), OPEN, True, False),
    ]


def test_a_delete_ends_the_last_version_and_marks_it(spark: SparkSession) -> None:
    df = build_versions(events(spark, event("I", 1), event("D", 7)), ["id"])
    assert timeline(df) == [("Analyst", day(1), day(7), False, True)]


def test_after_a_move_to_a_new_server_the_new_values_win(spark: SparkSession) -> None:
    """A new server starts with a low log position. This is the order of a full copy and the changes around it."""
    before = int(change_seq(place(0, 239_057_184), 1))
    copied = int(change_seq(place(1, 26_000_000), 1))
    later = int(change_seq(place(1, 26_000_500), 1))
    story = events(
        spark,
        event("I", 1, "40000", seq=before),
        event("I", 3, "40000", seq=copied),
        event("U", 5, "55000", seq=later),
    )
    assert timeline(build_versions(story, ["id"])) == [
        ("40000", day(1), day(5), False, False),
        ("55000", day(5), OPEN, True, False),
    ]


def test_a_record_that_comes_back_gets_a_new_version_after_the_gap(spark: SparkSession) -> None:
    df = build_versions(events(spark, event("I", 1), event("D", 3), event("I", 9)), ["id"])
    assert timeline(df) == [("Analyst", day(1), day(3), False, True), ("Analyst", day(9), OPEN, True, False)]


def test_a_save_that_changes_nothing_makes_no_version(spark: SparkSession) -> None:
    # updated_at differs on every row here, and that alone is not a change.
    df = build_versions(events(spark, event("I", 1), event("U", 2), event("U", 3)), ["id"])
    assert timeline(df) == [("Analyst", day(1), OPEN, True, False)]


def test_the_same_change_arriving_twice_counts_once(spark: SparkSession) -> None:
    change = event("U", 5, "Manager")
    df = build_versions(events(spark, event("I", 1), change, event("U", 5, "Manager", batch=2)), ["id"])
    assert [v[0] for v in timeline(df)] == ["Analyst", "Manager"]


def test_order_comes_from_the_change_number_not_the_clock(spark: SparkSession) -> None:
    # The clock jumped back two days between change 1 and 2.
    df = build_versions(events(spark, event("I", 5, seq=1), event("U", 3, "Manager", seq=2)), ["id"])
    assert timeline(df) == [
        ("Analyst", day(5), day(5), False, False),
        ("Manager", day(5), OPEN, True, False),
    ]


def test_a_delete_of_something_never_seen_is_ignored(spark: SparkSession) -> None:
    assert timeline(build_versions(events(spark, event("D", 4)), ["id"])) == []


def test_a_new_empty_column_does_not_change_old_versions(spark: SparkSession) -> None:
    before = events(spark, event("I", 1))
    after = before.selectExpr("*", "CAST(NULL AS string) AS work_email")
    old, new = (build_versions(df, ["id"]).select("_row_hash").collect()[0][0] for df in (before, after))
    assert old == new


HISTORY = [
    event("I", 1, batch=1), event("I", 1, key="e2", batch=1),
    event("U", 4, "Manager", batch=2), event("U", 8, "Director", batch=2),
    event("U", 6, "Senior Manager", batch=3),  # late: belongs between the two above
    event("U", 8, "Director", batch=3),  # a repeat
    event("D", 9, key="e2", batch=3), event("I", 11, "Contractor", key="e2", batch=4),
]  # fmt: skip


@pytest.fixture(scope="module")
def loaded(spark: SparkSession) -> DataFrame:
    """The history above, loaded in four batches."""
    seen: list[tuple] = []
    for batch in (1, 2, 3, 4):
        fresh = [e for e in HISTORY if e[9] == batch]
        seen += fresh
        touched = events(spark, *fresh).select("id").distinct()
        versions = build_versions(events(spark, *seen).join(touched, "id", "left_semi"), ["id"])
        sync(spark, "silver.people", versions, ["id", "_change_seq"], COMPARE, touched)
    return spark.table("lakehouse.silver.people")


def test_loading_in_batches_gives_the_same_history_as_loading_at_once(
    spark: SparkSession, loaded: DataFrame
) -> None:
    at_once = build_versions(events(spark, *HISTORY), ["id"])
    for key in ("e1", "e2"):
        assert timeline(loaded, key) == timeline(at_once, key)
    assert [v[0] for v in timeline(loaded)] == ["Analyst", "Manager", "Senior Manager", "Director"]


def test_running_a_batch_again_writes_nothing(spark: SparkSession, loaded: DataFrame) -> None:
    touched = events(spark, *HISTORY).select("id").distinct()
    versions = build_versions(events(spark, *HISTORY), ["id"])
    changes = sync(spark, "silver.people", versions, ["id", "_change_seq"], COMPARE, touched)
    assert changes.total == 0
    assert spark.sql("SELECT count(*) FROM lakehouse.silver.people.snapshots").collect()[0][0] == 4


def test_a_rebuilt_table_is_checked_again_even_when_the_rebuild_breaks_off(
    spark: SparkSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    marks = {"silver": 1, "check": 1}

    @contextmanager
    def job_run(*_: str):
        yield Counts()

    def power_cut(*_: object) -> None:
        assert marks["check"] == 0, "written down before the first row changes"
        raise RuntimeError("power cut")

    monkeypatch.setattr(job, "job_run", job_run)
    monkeypatch.setattr(job, "get_watermark", lambda _, layer, __: marks[layer])
    monkeypatch.setattr(job, "set_watermark", lambda _, layer, __, value: marks.update({layer: value}))
    monkeypatch.setattr(job, "sync", power_cut)
    table = "lakehouse.bronze.leave_of_absence"
    events(spark, event("I", 1)).writeTo(table).using("iceberg").createOrReplace()
    try:
        assert job.update_table(spark, "leave_of_absence") == 0, "nothing new, so nothing to do"
        assert marks["check"] == 1
        with pytest.raises(RuntimeError, match="power cut"):
            job.update_table(spark, "leave_of_absence", rebuild=True)
    finally:
        spark.sql(f"DROP TABLE {table}")
    assert marks["check"] == 0
