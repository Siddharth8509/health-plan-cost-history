"""The capture buffer: what one change from the database log becomes, without needing a database."""

import json
from datetime import datetime, timezone
from decimal import Decimal

from src.sources.hr.capture.service import ChangeBuffer, lsn_to_int

BEGIN = {"action": "B", "lsn": "0/16B3748", "timestamp": "2026-08-14 09:30:00.12+00"}


def column(name, value, kind="text"):
    return {"name": name, "type": kind, "value": value}


def feed(buffer, *events, end=5000):
    for event in events:
        buffer.add(json.dumps(event), end)


def test_update_keeps_a_large_value_that_postgres_left_out():
    buffer = ChangeBuffer()
    update = {
        "action": "U",
        "table": "employee",
        "columns": [column("id", "e1"), column("zip_code", "86001")],
        "identity": [column("id", "e1"), column("zip_code", "85004"), column("address", "x" * 9000)],
    }
    feed(buffer, BEGIN, update, {"action": "C"})
    [change] = buffer.take()["employee"]
    assert change.values == {"id": "e1", "zip_code": "86001", "address": "x" * 9000}


def test_a_value_set_to_null_does_not_get_the_old_value_back():
    buffer = ChangeBuffer()
    update = {
        "action": "U",
        "table": "employee",
        "columns": [column("id", "e1"), column("termination_date", None)],
        "identity": [column("id", "e1"), column("termination_date", "2026-05-01")],
    }
    feed(buffer, BEGIN, update, {"action": "C"})
    assert buffer.take()["employee"][0].values["termination_date"] is None


def test_changes_in_one_transaction_share_a_position_and_keep_their_order():
    buffer = ChangeBuffer()
    row = {"action": "I", "table": "employee", "columns": [column("id", "e1")]}
    feed(buffer, BEGIN, row, {**row, "action": "D", "identity": row["columns"]}, {"action": "C"})
    first, second = buffer.take()["employee"]
    assert (first.op, second.op) == ("I", "D")
    assert first.log_position == second.log_position == lsn_to_int("0/16B3748")
    assert first.change_seq < second.change_seq
    assert first.committed_at == datetime(2026, 8, 14, 9, 30, 0, 120000, tzinfo=timezone.utc)


def test_nothing_may_be_confirmed_past_an_unfinished_transaction():
    buffer = ChangeBuffer()
    feed(buffer, BEGIN, {"action": "C"}, end=1000)
    feed(buffer, BEGIN, {"action": "I", "table": "employee", "columns": [column("id", "e2")]}, end=2000)
    assert buffer.in_transaction
    assert buffer.commit_end == 1000


def test_exact_decimals_and_unknown_tables():
    buffer = ChangeBuffer()
    benefit = {"action": "I", "table": "benefit", "columns": [column("premium", 519.1, "numeric(12,2)")]}
    feed(buffer, BEGIN, benefit, {**benefit, "table": "not_ours"}, {"action": "C"})
    taken = buffer.take()
    assert list(taken) == ["benefit"]
    assert taken["benefit"][0].values["premium"] == Decimal("519.1")
    assert buffer.size == 0


def test_a_changed_key_ends_the_old_record_and_starts_a_new_one():
    """Otherwise the old doctor stays in gold for ever, next to the new one."""
    buffer = ChangeBuffer()
    update = {
        "action": "U",
        "table": "provider_preference",
        "columns": [column("npi", 222, "integer"), column("onboarding_period_id", "p1"), column("name", "Dr. Two")],
        "identity": [column("npi", 111, "integer"), column("onboarding_period_id", "p1"), column("name", "Dr. One")],
    }  # fmt: skip
    feed(buffer, BEGIN, update, {"action": "C"})
    ended, started = buffer.take()["provider_preference"]
    assert (ended.op, dict(ended.values)) == (
        "D",
        {"npi": 111, "onboarding_period_id": "p1", "name": "Dr. One"},
    )
    assert (started.op, dict(started.values)) == (
        "I",
        {"npi": 222, "onboarding_period_id": "p1", "name": "Dr. Two"},
    )
    assert ended.change_seq < started.change_seq


def test_an_update_that_keeps_the_key_stays_one_update():
    buffer = ChangeBuffer()
    row = [column("npi", 111, "integer"), column("onboarding_period_id", "p1")]
    update = {
        "action": "U",
        "table": "provider_preference",
        "columns": [*row, column("phone", "1")],
        "identity": row,
    }
    feed(buffer, BEGIN, update, {"action": "C"})
    assert [c.op for c in buffer.take()["provider_preference"]] == ["U"]


def test_when_a_column_gets_another_type_the_newest_type_counts():
    buffer = ChangeBuffer()
    for kind in ("numeric(12,2)", "numeric(12,4)"):
        feed(
            buffer,
            BEGIN,
            {"action": "I", "table": "benefit", "columns": [column("premium", 1.5, kind)]},
            {"action": "C"},
        )
    assert buffer.types["benefit"] == {"premium": "numeric(12,4)"}
