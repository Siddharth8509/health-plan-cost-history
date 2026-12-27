"""Landing files: names, types and the order of changes."""

import io
from datetime import datetime, timezone
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from src.sources.hr.capture.files import (
    Change,
    Refused,
    arrow_type,
    change_key,
    change_seq,
    copy_notes,
    load_key,
    parse_time,
    read_copy_notes,
    to_parquet,
)

NOON = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("pg_type", "expected"),
    [
        ("numeric(12,2)", pa.decimal128(12, 2)),
        ("timestamp(3) with time zone", pa.timestamp("us", tz="UTC")),
        ("double precision", pa.float64()),
        ("smallint", pa.int32()),
        ("uuid[]", pa.string()),
        ("app.gender", pa.string()),
        ("jsonb", pa.string()),
        ("character varying(255)", pa.string()),
    ],
)
def test_types(pg_type, expected):
    assert arrow_type(pg_type) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-08-14 12:00:00+00", NOON),
        ("2026-08-14 12:00:00.12+00", NOON.replace(microsecond=120000)),
        ("2026-08-14T12:00:00Z", NOON),
        ("2026-08-14 17:30:00+05:30", NOON),
        ("2026-08-14 17:30:00+0530", NOON),
    ],
)
def test_times_are_utc(text, expected):
    assert parse_time(text) == expected


def test_bad_time_is_refused():
    with pytest.raises(ValueError, match="Not a timestamp"):
        parse_time("14/08/2026")


def test_change_numbers_sort_as_text():
    assert change_seq(9, 2) < change_seq(9, 10) < change_seq(10, 1)
    assert len(change_seq(1, 1)) == 30


def test_file_has_dms_columns_first_and_no_readable_ssn():
    types = {"id": "uuid", "ssn": "text", "premium": "numeric(12,2)"}
    rows = [
        Change("I", NOON, 7, 1, {"id": "a", "ssn": "666-12-3456", "premium": Decimal("519.1")}),
        Change("D", NOON, 7, 2, {"id": "a"}),
    ]
    table = pq.read_table(io.BytesIO(to_parquet("employee", rows, types, b"key")))
    assert table.column_names == [
        "Op",
        "dms_timestamp",
        "dms_change_seq",
        "dms_stream_position",
        "id",
        "ssn",
        "premium",
    ]
    first, second = table.to_pylist()
    assert first["premium"] == Decimal("519.10")
    assert "666" not in first["ssn"][:3]
    assert len(first["ssn"]) == 64
    assert second["ssn"] is None


def test_same_ssn_same_code_only_with_the_same_key():
    def code(ssn, key):
        change = Change("I", NOON, 1, 1, {"ssn": ssn})
        file = to_parquet("employee", [change], {"ssn": "text"}, key)
        return pq.read_table(io.BytesIO(file))["ssn"][0].as_py()

    assert code("666-12-3456", b"k") == code("666123456", b"k")
    assert code("666-12-3456", b"k") != code("666-12-3456", b"other")


def test_file_names():
    assert load_key("employee") == "hr/app/employee/LOAD00000001.parquet"
    assert change_key("employee", NOON) == "hr/app/employee/2026/08/14/20260814-120000000000.parquet"


@pytest.mark.parametrize("nothing", ["Applied for", "N/A", "unknown", " ", ""])
def test_a_text_without_digits_gets_no_code(nothing):
    """One code for all of them would make strangers look like the same person."""
    file = to_parquet("employee", [Change("I", NOON, 1, 1, {"ssn": nothing})], {"ssn": "text"}, b"key")
    assert pq.read_table(io.BytesIO(file))["ssn"].to_pylist() == [None]


@pytest.mark.parametrize(
    ("pg_type", "good", "odd"),
    [
        ("timestamp(3) with time zone", "2026-08-14 12:00:00+00", "infinity"),
        ("numeric", Decimal("0.5"), Decimal("0.123456789012")),
        ("numeric(12,2)", Decimal("519.12"), Decimal("519.1251")),
        ("numeric", Decimal("0.5"), Decimal("NaN")),
        ("double precision", 0.5, float("nan")),
        ("real", 0.5, "-Infinity"),
        ("integer", 5, "five"),
    ],
)
def test_a_value_that_does_not_fit_is_left_empty_only_for_those_who_ask_for_it(pg_type, good, odd):
    rows = [Change("I", NOON, 1, i, {"id": i, "x": v}) for i, v in enumerate((good, odd, good), 1)]
    types = {"id": "integer", "x": pg_type}
    with pytest.raises((ValueError, TypeError, ArithmeticError)):
        to_parquet("employee", rows, types, b"key")
    refused = Refused()
    file = to_parquet("employee", rows, types, b"key", refused)
    stored = pq.read_table(io.BytesIO(file))["x"].to_pylist()
    assert [v is None for v in stored] == [False, True, False]
    assert (refused.count, refused.example) == ({"x": 1}, {"x": rows[1]})


@pytest.mark.parametrize(
    ("pg_type", "from_the_log", "from_a_copy", "stored"),
    [
        ("character(5)", "AB   ", "AB", "AB"),
        ("bytea", "00ff", r"\x00ff", r"\x00ff"),
        ("bytea", "", r"\x", r"\x"),
    ],
)
def test_the_log_and_a_copy_write_a_value_differently_but_it_is_stored_once(
    pg_type, from_the_log, from_a_copy, stored
):
    """Otherwise every resync would make a new version of a record that nobody changed."""
    rows = [Change("I", NOON, 1, i, {"x": v}) for i, v in enumerate((from_the_log, from_a_copy), 1)]
    file = to_parquet("employee", rows, {"x": pg_type}, b"key")
    assert pq.read_table(io.BytesIO(file))["x"].to_pylist() == [stored, stored]


def test_a_full_copy_without_rows_still_says_when_it_was_made():
    file = to_parquet("employee", [], {"id": "uuid"}, b"key", notes=copy_notes(4711, NOON))
    assert pq.read_table(io.BytesIO(file)).num_rows == 0
    assert read_copy_notes(file) == (f"{4711:020d}", NOON)


def test_the_tax_number_of_an_employer_is_coded_like_a_social_security_number():
    """The owner of a small company may use their own number for it."""
    owner = Change("I", NOON, 1, 1, {"tax_id": "666-12-3456", "ssn": "666-12-3456"})
    file = to_parquet("employee", [owner], {"tax_id": "text", "ssn": "text"}, b"key")
    [row] = pq.read_table(io.BytesIO(file)).to_pylist()
    assert row["tax_id"] == row["ssn"]
    assert len(row["tax_id"]) == 64
