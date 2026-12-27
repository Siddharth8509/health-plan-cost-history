"""Personal numbers never get into the lake in readable form, also not from a column that nobody has looked at yet."""

from __future__ import annotations

import io
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from src.sources.hr.capture.files import Change, to_parquet
from src.sources.hr.personal import coder
from src.sources.hr.tables import PII_COLUMNS, TABLES, known_columns
from src.utils.hashing import pii_code
from tools.data_generator.store import read_columns

NOON = datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc)
SCHEMA_SQL = Path(__file__).parents[4] / "src/sources/hr/ddl/schema.sql"
NUMBER = "666-12-3456"


def stored(column: str, pg_type: str, value: Any, table: str = "employee") -> Any:
    """What the file has for a value of the application."""
    file = to_parquet(table, [Change("I", NOON, 1, 1, {column: value})], {column: pg_type}, b"key")
    return pq.read_table(io.BytesIO(file))[column][0].as_py()


@pytest.mark.parametrize(
    ("column", "pg_type"),
    [
        ("spouse_ssn", "text"), ("spouseSsn", "text"), ("ssn2", "character varying(11)"), ("dependent_ssns", "text[]"),
        ("itin", "text"), ("social_security_number", "text"), ("soc_sec_no", "text"), ("taxpayer_id", "text"),
        ("tax_identification_number", "text"), ("fein", "text"), ("national_id", "text"), ("tax_id_2", "text"),
        ("ssn_number", "bigint"), ("itin", "numeric(9,0)"),
    ],
)  # fmt: skip
def test_a_new_column_with_the_name_of_a_personal_number_is_coded(column: str, pg_type: str) -> None:
    value = NUMBER if "(9,0)" not in pg_type and pg_type != "bigint" else 666123456
    assert stored(column, pg_type, value) == pii_code(NUMBER, b"key")


@pytest.mark.parametrize(
    "column",
    [
        "ssn_last_four",
        "last4ssn",
        "spousessn",
        "ssnumber",
        "ss_no",
        "employer_identification_number",
        "federal_id",
    ],
)
def test_the_last_four_digits_are_coded_too_but_a_word_stays(column: str) -> None:
    """There are only 10,000 of them, and with a name and a date of birth they are enough to pretend to be somebody."""
    assert stored(column, "text", "3456") == pii_code("3456", b"key")
    assert stored(column, "text", "unknown") == "unknown"


@pytest.mark.parametrize(
    "value",
    [NUMBER, "666 12 3456", "666123456", " 666123456 ", "98-7654321", "SSN-666-12-3456", "her number is 666-12-3456, call back",
     '{"spouse": {"number": "666123456"}}', "{666123456,NULL}", "SSN 666123456", "ssn666123456", "id666123456", "666123456A",
     "her number is 666123456, call back", "666123456.", "(666123456)", "666123456; 666123457", "note\n666123456",
     "666-12-3456-01", "666123456-01", "2026-666123456", "666.12.3456", "666/12/3456", "666_12_3456", "666\u201312\u20133456",
     "666\u00a012\u00a03456", "666 - 12 - 3456", "EIN98-7654321", "98\u20137654321",
     "0b9f7c1e-1234-4123-8123-123456789012 666123456"],
)  # fmt: skip
def test_a_new_column_with_any_other_name_is_judged_by_each_value(value: str) -> None:
    assert stored("reference", "text", value) == pii_code(value, b"key")


@pytest.mark.parametrize(
    "value",
    ["90210", "90210-1234", "(555) 123-4567", "555-123-4567", "+1 555 123 4567", "5551234567", "2026-08-14",
     "2026-08-14 12:00:00.123+00", "0b9f7c1e-1234-4123-8123-123456789012", "0b9f7c1e-1234-4123-8a12-1234567abcde",
     "0B9F7C1E-1234-4123-8A12-1234567ABCDE", "9e107d9d372bb682a123456789f0b2c4", "40.7127753", "-73.9876543", "0.123456789",
     "123456789.50", "2026-08-14T12:00:00.123456789Z", "12345678", "1234567890", "$1,234.56", "Main Street 12", '{"plan": 12, "zip": "90210"}', "", "yes"],
)  # fmt: skip
def test_zip_codes_phone_numbers_dates_and_ids_stay_as_they_are(value: str) -> None:
    assert stored("reference", "text", value) == value


@pytest.mark.parametrize(
    ("column", "pg_type", "value", "kept"),
    [
        ("ssn_verified", "boolean", True, True),
        ("ssn_checked_at", "timestamp(3) with time zone", "2026-08-14 12:00:00+00", NOON),
        ("ssn_issued_on", "date", "2026-08-14", "2026-08-14"),
        ("social_security_wages", "numeric(12,2)", "1234.50", 1234.5),
        ("ssn_type", "text", "type 2", "type 2"),
        ("customer_number", "bigint", 123456789, 123456789),
        ("tax_notes", "text", "form 1095", "form 1095"),
        ("social_security_income", "bigint", 41000, 41000),
        ("ein_count", "integer", 2, 2),
        ("businessname", "text", "Bakery 12", "Bakery 12"),
        ("business_number", "bigint", 4711, 4711),
        ("employer_id", "text", "E-12", "E-12"),
        ("meeting", "text", "room 12", "room 12"),
    ],
)
def test_what_only_belongs_to_such_a_number_stays_as_it_is(
    column: str, pg_type: str, value: Any, kept: Any
) -> None:
    assert stored(column, pg_type, value) == kept


def test_we_know_every_column_of_the_application() -> None:
    assert {t: known_columns(t) for t in TABLES} == {
        t: set(columns) for t, columns in read_columns(SCHEMA_SQL).items()
    }
    assert known_columns("something_new") == frozenset()


def test_of_the_columns_we_know_only_the_personal_numbers_are_coded() -> None:
    """Whoever adds a column to schema.sql says that it was looked at. One with such a name belongs in PII_COLUMNS."""
    known = [(t, c, kind) for t, columns in read_columns(SCHEMA_SQL).items() for c, kind in columns.items()]
    assert len(known) > 400
    coded = {(t, c) for t, c, kind in known if coder(t, c, kind)}
    assert coded == {(t, c) for t, c, _ in known if c in PII_COLUMNS}
    assert {c for _, c in coded} == PII_COLUMNS


def test_a_column_we_know_is_not_judged_by_its_values() -> None:
    assert stored("address", "text", "666-12-3456 Main Street") == "666-12-3456 Main Street"
    assert "address" in known_columns("employee")
