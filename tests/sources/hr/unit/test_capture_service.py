"""When capture confirms, when it reports that it is alive, and what it needs before it starts. No database needed."""

import io
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pyarrow.parquet as pq
import pytest

from src.sources.hr.capture import files, server, service
from src.sources.hr.capture.files import place
from src.sources.hr.capture.service import Capture


def column(name, value, kind="text"):
    return {"name": name, "type": kind, "value": value}


class Cursor:
    """Remembers what was confirmed to Postgres."""

    def __init__(self, wal_end=0):
        self.wal_end = wal_end
        self.confirmed = []

    def send_feedback(self, write_lsn, flush_lsn, force):
        self.confirmed.append(flush_lsn)


@pytest.fixture
def stored(monkeypatch):
    """The files that capture writes, by path."""
    found = {}
    monkeypatch.setattr(files.object_store, "put", lambda key, body: found.update({key: body.read()}))
    return found


@pytest.fixture
def refused(monkeypatch):
    """What is reported as refused: (table, reason, number of rows, example)."""
    found = []
    monkeypatch.setattr(files, "record_rejected", lambda _pipeline, *row: found.append(row))
    monkeypatch.setattr(service, "record_rejected", lambda _pipeline, *row: found.append(row))
    return found


@pytest.fixture
def capture(monkeypatch, stored):
    monkeypatch.setenv("PII_HASH_KEY", "test-key")
    monkeypatch.setattr(service.settings, "source_db", lambda user: user)
    found = Capture()
    monkeypatch.setattr(found, "_record", lambda *_: None)
    return found


def transaction(capture, *events, lsn, end, finished=True):
    capture.buffer.add(
        json.dumps({"action": "B", "lsn": f"0/{lsn:X}", "timestamp": "2026-08-14 09:30:00+00"}), lsn
    )
    for event in events:
        capture.buffer.add(json.dumps(event), lsn)
    if finished:
        capture.buffer.add(json.dumps({"action": "C"}), end)


def saved(table="employee", **values):
    return {"action": "I", "table": table, "columns": [column(n, v) for n, v in values.items()]}


# ---------------------------------------------------------------------- confirming
def test_a_flush_in_the_middle_of_a_transaction_confirms_only_the_one_before(capture, stored):
    transaction(capture, saved(id="e1"), lsn=100, end=200)
    transaction(capture, saved(id="e2"), lsn=300, end=400, finished=False)
    cursor = Cursor()
    capture._flush(cursor)
    assert len(stored) == 1, "both rows are stored"
    assert cursor.confirmed == [200], "but if we crash now, Postgres has to send e2 again"


def test_a_quiet_moment_confirms_everything_but_never_during_a_transaction(capture):
    cursor = Cursor(wal_end=900)
    transaction(capture, lsn=300, end=400, finished=False)
    capture._confirm_when_idle(cursor)
    assert cursor.confirmed == []
    capture.buffer.add(json.dumps({"action": "C"}), 400)
    capture._confirm_when_idle(cursor)
    assert cursor.confirmed == [900]


# ---------------------------------------------------------------------- values that fit in no file
def test_one_odd_value_is_left_empty_and_reported_and_the_rest_is_stored(capture, stored, refused):
    period = {
        "action": "I",
        "table": "onboarding_period",
        "columns": [column("id", "p1"), column("waived_at", "infinity", "timestamp(3) with time zone"), column("allowance", 300, "integer")],
    }  # fmt: skip
    transaction(capture, period, lsn=100, end=200)
    cursor = Cursor()
    capture._flush(cursor)
    [content] = stored.values()
    [row] = pq.read_table(io.BytesIO(content)).to_pylist()
    assert (row["id"], row["waived_at"], row["allowance"]) == ("p1", None, 300)
    assert cursor.confirmed == [200], "the next change can come"
    [(table, reason, count, example)] = refused
    assert (table, count) == ("onboarding_period", 1)
    assert "waived_at" in reason
    assert "p1" in example


# ---------------------------------------------------------------------- the starting point
@pytest.fixture
def waiting(monkeypatch, capture):
    """Runs one round of waiting. Returns whether capture may start, and how often it said that it is alive."""

    def run(slots, state):
        alive = []
        monkeypatch.setattr(service, "query", lambda *_: slots)
        monkeypatch.setattr(service, "get_state", state.get)
        monkeypatch.setattr(capture, "_heartbeat", lambda: alive.append(datetime.now(timezone.utc)))
        monkeypatch.setattr(service.time, "sleep", lambda _: capture.stop())
        return capture._wait_for_slot(), len(alive)

    return run


def test_before_the_first_load_waiting_is_normal(waiting):
    assert waiting([], {}) == (False, 1)


def test_without_a_starting_point_after_the_first_load_capture_keeps_silent_so_that_the_alert_fires(waiting):
    assert waiting([], {"source_loaded": "yes"}) == (False, 0)


def test_a_starting_point_of_a_resync_that_never_finished_is_not_used(waiting):
    slot = [("reserved",)]
    assert waiting(slot, {"source_loaded": "yes", "resync": service.UNFINISHED}) == (False, 0)


@pytest.mark.parametrize("resync", [None, "2026-12-26T10:00:00+00:00"])
def test_capture_starts_when_there_is_a_starting_point(waiting, resync):
    assert waiting([("reserved",)], {"source_loaded": "yes", "resync": resync}) == (True, 0)


def test_capture_refuses_to_continue_after_postgres_deleted_changes(waiting):
    with pytest.raises(RuntimeError, match="resync"):
        waiting([("lost",)], {"source_loaded": "yes"})


def test_a_table_that_logs_only_part_of_the_old_row_is_reported(monkeypatch, capture, refused):
    monkeypatch.setattr(service, "query", lambda *_: [("new_table",)])
    capture._check_old_rows()
    [(table, reason, _)] = refused
    assert table == "new_table"
    assert "resync" in reason


# ---------------------------------------------------------------------- after a restore or a move
class Replication:
    """A connection to a database server that says who it is. One transaction waits in its log."""

    def __init__(self, system):
        self.system, self.reading, self.closed = system, False, False
        self.wal_end, self.confirmed = 0, []
        row = {"action": "I", "table": "employee", "columns": [column("id", "e1")]}
        begin = {"action": "B", "lsn": "0/64", "timestamp": "2026-08-14 09:30:00+00"}
        self.log = [begin, row, {"action": "C"}]

    def cursor(self):
        return self

    __enter__ = cursor

    def __exit__(self, *_):
        pass

    def execute(self, command):
        assert command == "IDENTIFY_SYSTEM"
        assert not self.reading

    def fetchone(self):
        return self.system, 1, "0/C8", None

    def start_replication(self, **_):
        self.reading = True

    def read_message(self):
        return SimpleNamespace(payload=json.dumps(self.log.pop(0)), data_start=200) if self.log else None

    def send_feedback(self, write_lsn, flush_lsn, force):
        self.confirmed.append(flush_lsn)

    def close(self):
        self.closed = True


@pytest.fixture
def start(monkeypatch, capture):
    """Starts capture against a server, and lets it read what is there."""

    def run(system, state, read_before=0):
        replication = Replication(system)
        monkeypatch.setattr(service.settings, "source_db", lambda _: SimpleNamespace(connect_args=dict))
        monkeypatch.setattr(service.psycopg2, "connect", lambda **_: replication)
        monkeypatch.setattr(service, "confirmed_before", lambda _: read_before)
        monkeypatch.setattr(server, "get_state", state.get)
        monkeypatch.setattr(server, "set_state", state.__setitem__)
        monkeypatch.setattr(capture, "_wait_for_slot", lambda: True)
        monkeypatch.setattr(capture, "_check_old_rows", lambda: None)
        monkeypatch.setattr(capture, "_heartbeat", lambda: None)
        capture.run(until=lambda: not replication.log)
        return replication

    return run


def known(system, generation):
    return {server.CAPTURED: json.dumps({"generation": generation, "system": system, "timeline": 1})}


def test_capture_never_reads_on_from_another_server(start, stored):
    """Its changes would get lower numbers than the ones we have, and the old values would win for ever."""
    with pytest.raises(RuntimeError, match=r"run\.cmd resync"):
        start("new", known("old", 0))
    assert stored == {}


def test_changes_after_a_full_copy_carry_its_generation(start, stored):
    replication = start("new", known("new", 3))
    [content] = stored.values()
    [row] = pq.read_table(io.BytesIO(content)).to_pylist()
    assert row["dms_stream_position"] == f"{place(3, 0x64):020d}"
    assert row["dms_change_seq"] == f"{place(3, 0x64):020d}{1:010d}"
    assert replication.confirmed == [200], "Postgres knows nothing of generations"
    assert replication.closed


def test_after_a_restart_capture_still_knows_how_far_it_was(start, capture):
    """It writes this number down when it reports that it is alive. A 0 would hide that a database was put back."""
    start("old", known("old", 0), read_before=200)
    assert capture.confirmed == 200
