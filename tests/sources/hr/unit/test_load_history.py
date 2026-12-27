"""Turning the workbook's events into files."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from src.sources.hr import load_history as lh

START = lh.HISTORY_START
COMPANY = ("c1",)


def event(when, op, values, key=COMPANY, table="employer"):
    return lh.Event(when, op, table, key, values)


def test_changes_before_2026_are_folded_into_the_full_copy():
    events = [
        event(START - timedelta(days=90), "I", {"id": "c1", "name": "Old"}),
        event(START - timedelta(days=30), "U", {"name": "New"}),
        event(START + timedelta(days=3), "U", {"name": "Newest"}),
    ]
    history = lh.build_history(events)
    [first] = history.first["employer"]
    assert (first.op, first.values["name"], first.committed_at) == ("I", "New", START)
    [(where, [later])] = history.later.items()
    assert where == ("employer", date(2026, 1, 4))
    assert later.values == {"id": "c1", "name": "Newest"}
    assert later.change_seq > first.change_seq
    assert history.final["employer"][COMPANY]["name"] == "Newest"


def test_a_delete_carries_the_row_as_it_was():
    events = [
        event(START + timedelta(days=1), "I", {"id": "c1", "name": "A"}),
        event(START + timedelta(days=2), "D", {}),
    ]
    history = lh.build_history(events)
    [(_, changes)] = history.later.items()
    assert [(c.op, c.values["name"]) for c in changes] == [("I", "A"), ("D", "A")]
    assert history.final["employer"] == {}


def test_every_event_is_delivered_and_some_twice_or_late():
    count = 4000
    events = [event(START + timedelta(minutes=30 * i), "I", {"id": str(i)}, (str(i),)) for i in range(count)]
    delivered = [c for changes in lh.build_history(events).later.values() for c in changes]
    seen = {c.change_seq for c in delivered}
    assert len(seen) == count
    assert 5 < len(delivered) - count < 50


def test_files_break_where_the_replay_stops():
    days = lh.file_days(date(2026, 12, 15))
    assert set(lh.REPLAY_STOPS) <= set(days)
    assert date(2026, 8, 31) in days
    assert days == sorted(set(days))


def test_marital_status_is_absent_before_september():
    types = {"id": "uuid", "marital_status": "app.marital_status"}
    assert "marital_status" not in lh.columns_on(date(2026, 8, 31), "employee", types)
    assert "marital_status" in lh.columns_on(date(2026, 9, 6), "employee", types)
    assert "marital_status" in lh.columns_on(date(2026, 1, 4), "insured", types)


@pytest.mark.parametrize(
    ("cell", "pg_type", "expected"),
    [
        (310.5, "numeric(12,2)", Decimal("310.50")),
        (5.0, "integer", 5),
        ("", "text", None),
        ("00101AZ0010001", "text", "00101AZ0010001"),
        (
            "2026-08-14 09:30:00.120+00",
            "timestamp(3) with time zone",
            datetime(2026, 8, 14, 9, 30, 0, 120000, timezone.utc),
        ),
    ],
)
def test_cells_get_the_type_of_their_column(cell, pg_type, expected):
    assert lh.typed(cell, pg_type) == expected


def test_csv_keeps_text_and_numbers_exact():
    rows = [{"id": "00101AZ0010001", "age_0": 311.4, "age_1": 312.0, "name": 'A, "B"'}]
    assert lh.to_csv(["id", "age_0", "age_1", "name", "missing"], rows) == (
        b'id,age_0,age_1,name,missing\n00101AZ0010001,311.4,312,"A, ""B""",\n'
    )


@pytest.mark.parametrize(
    ("state", "said", "not_said"),
    [
        ({"source_loaded": "2026-12-26"}, ("already in place", "run.cmd load-history"), "already loaded"),
        (
            {"source_loaded": "2026-12-26", "history_loaded": "2026-12-27"},
            ("already loaded", "run.cmd reset"),
            "in place",
        ),
    ],
    ids=["the replay failed or never ran", "everything is loaded"],
)
def test_a_second_start_says_what_is_true_and_what_to_do(monkeypatch, caplog, state, said, not_said):
    monkeypatch.setattr(lh, "get_state", state.get)
    monkeypatch.setattr(lh, "column_types", lambda: pytest.fail("it would load the files again"))
    with caplog.at_level("INFO"):
        lh.prepare(Path("nowhere"))
    assert all(words in caplog.text for words in said)
    assert not_said not in caplog.text
