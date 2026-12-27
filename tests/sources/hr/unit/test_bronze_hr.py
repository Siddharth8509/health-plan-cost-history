"""From landing files to bronze: real files in a local folder and real Iceberg tables, no network."""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import date, datetime, timezone

import pytest

from src.sources.hr import job_bronze_hr as job
from src.sources.hr.capture.files import Change, copy_notes, load_key, place, to_parquet
from src.sources.hr.job_silver_hr_scd2 import build_versions
from src.utils.object_store import StoredFile
from src.utils.run_log import Counts

pytestmark = pytest.mark.spark
TABLE = "leave_of_absence"
TYPES = {"id": "uuid", "days": "integer", "pay": "numeric(12,2)"}
FIRST, WAITING = load_key(TABLE, 1), f"hr/app/{TABLE}/2026/08/01/20260801-120000000000.parquet"
SECOND, THIRD = load_key(TABLE, 2), load_key(TABLE, 3)


def at(day: int) -> datetime:
    return datetime(2026, 8, day, tzinfo=timezone.utc)


class Bronze:
    """Puts files in the landing folder and loads them, like the hourly job does."""

    def __init__(self, spark, folder):
        self.spark, self.folder = spark, folder
        self.batch = 0
        self.recorded: list[str] = []
        self.counts = Counts()

    def file(self, key, *rows, types=TYPES, position=0, day=1):
        """Each row is (operation, position, values). A full copy also says when it was made."""
        changes = [Change(op, at(day), where, i, values) for i, (op, where, values) in enumerate(rows, 1)]
        path = self.folder / key
        path.parent.mkdir(parents=True, exist_ok=True)
        notes = copy_notes(position, at(day)) if "/LOAD" in key else None
        path.write_bytes(to_parquet("agency", changes, types, b"key", notes=notes))
        return key

    def copy(self, key, position, *ids, day=9, types=TYPES):
        rows = [("I", position, {"id": i, "days": 1}) for i in ids]
        return self.file(key, *rows, types=types, position=position, day=day)

    def load(self, *keys):
        self.batch += 1
        return job.load_table(self.spark, TABLE, [StoredFile(k, "etag", 1) for k in keys], self.batch)

    def exists(self):
        return self.spark.catalog.tableExists(f"lakehouse.bronze.{TABLE}")

    def rows(self, *columns):
        found = self.spark.table(f"lakehouse.bronze.{TABLE}").orderBy("dms_change_seq", "_source_file")
        return [tuple(r) for r in found.select(*columns).collect()]

    def column_type(self, name):
        return dict(self.spark.table(f"lakehouse.bronze.{TABLE}").dtypes)[name]


@pytest.fixture
def bronze(spark, tmp_path, monkeypatch):
    found = Bronze(spark, tmp_path)

    @contextmanager
    def job_run(*_):
        found.counts = Counts()
        yield found.counts

    monkeypatch.setattr(job, "job_run", job_run)
    monkeypatch.setattr(job, "record_loaded_files", lambda rows: found.recorded.extend(r[0] for r in rows))
    monkeypatch.setattr(job.object_store, "spark_path", lambda key="": f"file:{tmp_path}/{key}")
    monkeypatch.setattr(job.object_store, "get", lambda key: (tmp_path / key).read_bytes())
    spark.sql(f"DROP TABLE IF EXISTS lakehouse.bronze.{TABLE}")
    yield found
    spark.sql(f"DROP TABLE IF EXISTS lakehouse.bronze.{TABLE}")


# ---------------------------------------------------------------------- which files there are
@pytest.fixture
def landing(monkeypatch):
    """Returns the files that would be loaded, out of those that are there."""

    def look(*keys, loaded=(), until=None):
        monkeypatch.setattr(
            job.object_store, "list_files", lambda _: [StoredFile(k, "etag", 1) for k in keys]
        )
        monkeypatch.setattr(job, "loaded_paths", lambda _: set(loaded))
        return {table: [f.key for f in files] for table, files in job.new_files(until).items()}

    return look


def test_only_new_files_are_loaded_and_the_replay_stops_where_it_should(landing):
    assert landing(FIRST, WAITING, SECOND, loaded=[FIRST]) == {TABLE: [WAITING, SECOND]}
    assert landing(FIRST, WAITING, until=date(2026, 7, 31)) == {TABLE: [FIRST]}


@pytest.mark.parametrize(
    "key",
    [
        f"hr/app/{TABLE}/LOAD0000000A.parquet",
        f"hr/app/{TABLE}/LOAD1.parquet",
        f"hr/app/{TABLE}/old/LOAD00000001.parquet",
        f"hr/app/{TABLE}/2026/02/31/20260231-120000000000.parquet",
        f"hr/app/{TABLE}/2026/08/01/20260801-120000000000.csv",
        f"hr/app/{TABLE}/2026/08/01",
        "hr/app/no_such_table/LOAD00000001.parquet",
        "hr/app/LOAD00000001.parquet",
    ],
)
def test_a_file_that_nobody_knows_is_an_error_and_never_skipped_in_silence(landing, key):
    with pytest.raises(RuntimeError, match=re.escape(key)):
        landing(FIRST, key)


# ---------------------------------------------------------------------- a resync
def test_a_record_that_disappeared_unseen_gets_a_delete_after_a_resync(bronze):
    bronze.load(bronze.copy(FIRST, 0, "a", "b"))
    assert bronze.load(bronze.copy(SECOND, 100, "a")) == 2
    assert bronze.rows("Op", "id", "dms_timestamp")[-1] == ("D", "b", datetime(2026, 8, 9))
    assert "1 record" in bronze.counts.message


def test_also_when_the_record_itself_is_still_waiting_in_a_file(bronze):
    """Its insert was captured but not loaded, its delete was lost. Bronze alone doesn't know that it existed."""
    bronze.load(bronze.copy(FIRST, 0, "a"))
    waiting = bronze.file(WAITING, ("I", 50, {"id": "c", "days": 3}))
    bronze.load(waiting, bronze.copy(SECOND, 100, "a"))
    assert [(op, i) for op, i in bronze.rows("Op", "id") if i == "c"] == [("I", "c"), ("D", "c")]


def test_also_when_nothing_was_loaded_before(bronze):
    bronze.load(bronze.copy(FIRST, 0, "a", "b"), bronze.copy(SECOND, 100, "a"))
    assert ("D", "b") in bronze.rows("Op", "id")


def test_a_record_made_after_the_copy_is_not_missing_from_it(bronze):
    bronze.load(bronze.copy(FIRST, 0, "a"))
    bronze.load(bronze.copy(SECOND, 100, "a"), bronze.file(WAITING, ("I", 150, {"id": "new"})))
    assert "D" not in {op for (op,) in bronze.rows("Op")}


def test_a_truncated_table_is_emptied_by_a_resync(bronze):
    bronze.load(bronze.copy(FIRST, 0, "a", "b"))
    assert bronze.load(bronze.copy(SECOND, 100)) == 2
    deletes = [r for r in bronze.rows("Op", "id", "dms_stream_position", "dms_timestamp") if r[0] == "D"]
    moment = (f"{100:020d}", datetime(2026, 8, 9))
    assert sorted(deletes) == [("D", "a", *moment), ("D", "b", *moment)]


def test_two_copies_that_wait_together_are_taken_in_order(bronze):
    bronze.load(bronze.copy(FIRST, 0, "a"))
    bronze.load(bronze.copy(THIRD, 200, "a"), bronze.copy(SECOND, 100, "b"))
    story = [(op, i) for op, i in bronze.rows("Op", "id")]
    assert story == [("I", "a"), ("I", "b"), ("D", "a"), ("I", "a"), ("D", "b")]


def test_the_first_change_after_a_copy_wins_from_it_and_a_new_record_stays(bronze):
    """The application goes on during a resync. Its first change can have exactly the position of the starting point,
    and the copy is stored one before it."""
    start = place(1, 100)
    bronze.load(bronze.copy(FIRST, 0, "a", "b"))
    changes = bronze.file(
        WAITING, ("U", start, {"id": "b", "days": 9}), ("I", start, {"id": "new", "days": 1})
    )
    bronze.load(bronze.copy(SECOND, start - 1, "a", "b"), changes)
    assert "D" not in {op for (op,) in bronze.rows("Op")}
    versions = build_versions(bronze.spark.table(f"lakehouse.bronze.{TABLE}"), ["id"]).where("_is_active")
    assert {r.id: r.days for r in versions.collect()} == {"a": 1, "b": 9, "new": 1}


def test_a_record_deleted_during_a_move_to_a_new_server_gets_a_delete(bronze):
    """The new server counts its log from a much lower position. The copy is still the newest thing we know."""
    old = bronze.file(WAITING, *(("I", place(0, 239_057_184), {"id": i, "days": 1}) for i in "ab"))
    bronze.load(bronze.copy(FIRST, 0), old)
    assert bronze.load(bronze.copy(SECOND, place(1, 26_000_000), "a")) == 2
    story = bronze.rows("Op", "id")
    assert story == [("I", "a"), ("I", "b"), ("I", "a"), ("D", "b")]


def test_an_empty_copy_of_an_unknown_table_makes_no_table(bronze):
    assert bronze.load(bronze.copy(SECOND, 100)) == 0
    assert not bronze.exists()
    assert bronze.recorded == [SECOND]


@pytest.mark.parametrize("ids", [("a",), ()], ids=["with rows", "empty"])
def test_a_crash_before_the_bookkeeping_loads_nothing_twice(bronze, monkeypatch, ids):
    bronze.load(bronze.copy(FIRST, 0, "a", "b"))
    copy = bronze.copy(SECOND, 100, *ids)

    def power_cut(_):
        raise RuntimeError("power cut")

    with monkeypatch.context() as m:
        m.setattr(job, "record_loaded_files", power_cut)
        with pytest.raises(RuntimeError, match="power cut"):
            bronze.load(copy)
    before = bronze.rows("dms_change_seq", "_source_file")
    assert bronze.load(copy) == 0
    assert bronze.rows("dms_change_seq", "_source_file") == before


# ---------------------------------------------------------------------- a column gets another type
@pytest.mark.parametrize(
    ("column", "old", "new", "value", "stored_as"),
    [
        ("days", "integer", "bigint", 5_000_000_000, "bigint"),
        ("pay", "numeric(12,2)", "numeric(14,2)", 123456789012.25, "decimal(14,2)"),
    ],
)
def test_a_column_that_becomes_wider_is_widened_and_keeps_every_value(
    bronze, column, old, new, value, stored_as
):
    bronze.load(bronze.file(FIRST, ("I", 0, {"id": "a", column: 7}), types=TYPES | {column: old}))
    bronze.load(bronze.file(WAITING, ("I", 50, {"id": "b", column: value}), types=TYPES | {column: new}))
    assert bronze.column_type(column) == stored_as
    assert [float(v) for (v,) in bronze.rows(column)] == [7, value]


def test_old_and_new_type_can_wait_together(bronze):
    before = bronze.file(FIRST, ("I", 0, {"id": "a", "days": 7}))
    after = bronze.file(
        WAITING, ("I", 50, {"id": "b", "days": 5_000_000_000}), types=TYPES | {"days": "bigint"}
    )
    bronze.load(before, after)
    assert bronze.rows("days") == [(7,), (5_000_000_000,)]


def test_a_type_that_would_lose_digits_is_refused_and_nothing_is_stored(bronze):
    bronze.load(bronze.file(FIRST, ("I", 0, {"id": "a", "pay": 1.25})))
    finer = bronze.file(
        WAITING, ("I", 50, {"id": "b", "pay": 1.1251}), types=TYPES | {"pay": "numeric(12,4)"}
    )
    with pytest.raises(RuntimeError, match=r"pay.*decimal\(12,4\).*decimal\(12,2\)"):
        bronze.load(finer)
    assert bronze.rows("id") == [("a",)]
    assert WAITING not in bronze.recorded


def test_after_renaming_the_old_column_the_new_type_is_welcome(bronze):
    """The repair that the README describes: the old values stay, under their new name."""
    bronze.load(bronze.file(FIRST, ("I", 0, {"id": "a", "pay": 1.25})))
    finer = bronze.file(
        WAITING, ("I", 50, {"id": "b", "pay": 1.1251}), types=TYPES | {"pay": "numeric(12,4)"}
    )
    bronze.spark.sql(f"ALTER TABLE lakehouse.bronze.{TABLE} RENAME COLUMN pay TO pay_2026")
    assert bronze.load(finer) == 1
    found = [
        (i, *(None if v is None else float(v) for v in both))
        for i, *both in bronze.rows("id", "pay_2026", "pay")
    ]
    assert found == [("a", 1.25, None), ("b", None, 1.1251)]
