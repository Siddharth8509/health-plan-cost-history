"""A new full copy: what it writes, and what is left when it fails halfway. No database needed."""

from __future__ import annotations

import io
from contextlib import contextmanager
from datetime import datetime, timezone

import pyarrow.parquet as pq
import pytest

from src.sources.hr.capture import files, resync
from src.sources.hr.capture.files import place
from src.sources.hr.capture.service import RESYNC, UNFINISHED

NOON = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)


class Source:
    """A database that answers the questions of a copy: the columns of a table first, then its rows, part by part."""

    def __init__(self, rows):
        self.rows, self.largest = list(rows), 0

    def cursor(self, name=None):
        self.name = name
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def execute(self, sql, params=None):
        self.asks_columns = "pg_attribute" in sql

    def fetchall(self):
        assert self.asks_columns, "all rows of a table at once don't fit in memory"
        return [("id", "uuid"), ("start_date", "text")]

    def fetchmany(self, size):
        assert self.name, "without a name, the database sends all rows at once"
        taken, self.rows = self.rows[:size], self.rows[size:]
        self.largest = max(self.largest, len(taken))
        return taken


@pytest.fixture
def stored(monkeypatch):
    found = {}
    monkeypatch.setenv("PII_HASH_KEY", "test-key")
    monkeypatch.setattr(files.object_store, "put", lambda key, body: found.update({key: body.read()}))
    return found


def test_an_empty_table_gets_a_file_too_or_nobody_would_know_that_it_is_empty(stored):
    assert resync.copy_table(Source([]), "leave_of_absence", 4711, 2, NOON) == 0
    [content] = stored.values()
    assert list(stored) == ["hr/app/leave_of_absence/LOAD00000002.parquet"]
    assert pq.read_table(io.BytesIO(content)).num_rows == 0
    assert files.read_copy_notes(content) == (f"{4711:020d}", NOON)


def test_every_row_of_a_copy_carries_the_moment_of_the_copy(stored):
    assert (
        resync.copy_table(Source([("a", None), ("b", "2026-01-01")]), "leave_of_absence", 4711, 2, NOON) == 2
    )
    [content] = stored.values()
    rows = pq.read_table(io.BytesIO(content)).to_pylist()
    assert [(r["Op"], r["id"], r["dms_timestamp"], r["dms_change_seq"]) for r in rows] == [
        ("I", "a", NOON, f"{4711:020d}{1:010d}"),
        ("I", "b", NOON, f"{4711:020d}{2:010d}"),
    ]


def test_a_large_table_is_read_in_parts_and_becomes_one_file(stored, monkeypatch):
    """Two files would be two copies: the second would say that all records of the first are gone."""
    monkeypatch.setattr(resync, "ROWS_AT_A_TIME", 3)
    source = Source((f"r{i}", None) for i in range(8))
    assert resync.copy_table(source, "leave_of_absence", 4711, 2, NOON) == 8
    assert source.largest == 3
    [content] = stored.values()
    rows = pq.read_table(io.BytesIO(content)).to_pylist()
    assert [r["id"] for r in rows] == [f"r{i}" for i in range(8)]
    assert [r["dms_change_seq"][-3:] for r in rows] == [f"{i:03d}" for i in range(1, 9)], (
        "the counter goes on"
    )


def test_odd_values_of_all_parts_are_reported_together(stored, monkeypatch):
    found = []
    monkeypatch.setattr(files, "record_rejected", lambda *row: found.append(row))
    monkeypatch.setattr(resync, "ROWS_AT_A_TIME", 2)
    monkeypatch.setattr(Source, "fetchall", lambda _: [("id", "uuid"), ("days", "double precision")])
    resync.copy_table(
        Source([("a", 1.0), ("b", "NaN"), ("c", 2.0), ("d", "NaN")]), "leave_of_absence", 9, 2, NOON
    )
    [(_, table, reason, count, example)] = found
    assert (table, count) == ("leave_of_absence", 2)
    assert "days" in reason
    assert '"b"' in example


@pytest.fixture
def source(monkeypatch):
    """A database with a starting point. Everything that happens to it is written down in order."""
    happened = []

    @contextmanager
    def only_one():
        happened.append("nobody else")
        yield
        happened.append("somebody else may")

    monkeypatch.setattr(resync, "only_one", only_one)

    class Connection:
        def close(self):
            happened.append("connection closed")

    monkeypatch.setattr(resync.settings, "source_db", lambda user: user)
    monkeypatch.setattr(resync, "query", lambda *_: [(False,)])
    monkeypatch.setattr(resync, "next_load_number", lambda: 2)
    monkeypatch.setattr(resync, "log_complete_old_rows", lambda: happened.append("old rows checked"))
    monkeypatch.setattr(resync, "replication_connection", lambda _: Connection())
    monkeypatch.setattr(
        resync, "new_starting_point", lambda *_: (happened.append("new slot"), (16, "snap"))[1]
    )
    monkeypatch.setattr(resync, "drop_slot", lambda *_: happened.append("slot dropped"))
    monkeypatch.setattr(resync, "server_of", lambda _: "server")
    monkeypatch.setattr(resync, "next_generation", lambda _: (happened.append("new generation"), 7)[1])
    monkeypatch.setattr(resync, "forget_what_was_confirmed", lambda _: happened.append("counts from zero"))
    monkeypatch.setattr(
        resync,
        "copy_tables",
        lambda _source, _snapshot, where, _number: (happened.append(("copied", where)), 5)[1],
    )
    monkeypatch.setattr(
        resync, "set_state", lambda name, value: happened.append((name, value if value == UNFINISHED else "finished"))
    )  # fmt: skip
    return happened


def test_a_finished_resync_says_so_only_at_the_end(source):
    assert resync.resync() == 5
    assert source == [
        "nobody else", "old rows checked", (RESYNC, UNFINISHED), "counts from zero", "new generation", "new slot",
        ("copied", place(7, 16)), "connection closed", (RESYNC, "finished"), "somebody else may",
    ]  # fmt: skip


def test_the_copy_stands_just_before_the_first_change_after_it():
    """That change can have exactly the position that Postgres calls the starting point. At the same place, the copied
    row could win from it, and a record that is new would look as if it was missing from the copy."""

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def execute(self, command):
            assert "EXPORT_SNAPSHOT" in command

        def fetchone(self):
            return "slot", "0/64", "snap", "wal2json"

    class Replication:
        cursor = Cursor

    assert resync.new_starting_point(Replication(), "slot", False) == (0x64 - 1, "snap")


def test_a_copy_that_fails_leaves_no_starting_point_behind(source, monkeypatch):
    """Capture would go on from it, and the changes before it would be missing without anybody knowing."""

    def disk_full(*_):
        raise OSError("disk full")

    monkeypatch.setattr(resync, "copy_tables", disk_full)
    with pytest.raises(OSError, match="disk full"):
        resync.resync()
    assert source[-2:] == ["connection closed", "slot dropped"]
    assert (RESYNC, "finished") not in source


def test_when_the_database_can_not_be_reached_the_old_starting_point_stays(source, monkeypatch):
    def nobody_there(_):
        raise ConnectionError("no answer")

    monkeypatch.setattr(resync, "replication_connection", nobody_there)
    with pytest.raises(ConnectionError):
        resync.resync()
    assert source == ["nobody else", "old rows checked"], "nothing was given up yet, so capture can go on"


def test_a_resync_never_runs_next_to_a_working_capture(source, monkeypatch):
    monkeypatch.setattr(resync, "query", lambda *_: [(True,)])
    with pytest.raises(RuntimeError, match="still running"):
        resync.resync()
    assert source == ["nobody else"]


def test_a_second_resync_at_the_same_moment_is_refused(monkeypatch):
    """Both would take the same number for their files, and one would throw away the starting point of the other."""

    class Busy:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        cursor = __enter__

        def execute(self, sql, params=None):
            assert "pg_try_advisory_lock" in sql

        def fetchone(self):
            return (False,)

    monkeypatch.setattr(resync.settings, "ops_db", lambda: "ops")
    monkeypatch.setattr(resync, "connection", lambda *_, **__: Busy())
    with pytest.raises(RuntimeError, match="Another resync"):
        resync.resync()
