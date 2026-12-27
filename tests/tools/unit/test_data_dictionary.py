"""The data dictionary reads names and types from the schema files, so the reader has to understand those."""

import io

import pytest

from src.sources.hr.tables import TABLES
from tools.data_dictionary import __main__ as dictionary
from tools.data_dictionary.__main__ import (
    APP_SCHEMA,
    LAKE_KEYS,
    OPS,
    Column,
    Descriptions,
    apply_change,
    lake_tables,
    missing_or_unknown,
    ops_tables,
    saved_from,
    sql_tables,
)

SQL = """
CREATE TABLE "user" (
    id     uuid PRIMARY KEY,
    boss   uuid REFERENCES "user" (id),
    amount numeric(12, 2) NOT NULL DEFAULT 0,   -- dollars
    tags   text[] DEFAULT '{}',
    UNIQUE (id, boss),
    FOREIGN KEY (id, boss)
        REFERENCES other (id, boss)
);
"""


@pytest.fixture
def descriptions():
    content = {
        "tables": {"t": "A table."},
        "common": {"id": "Unique identifier."},
        "patterns": [{"column": r"age_(\d+)", "text": "Price at age {0}."}],
        "columns": {"t": {"id": "Its own meaning.", "gone": "Removed last year."}},
    }
    return Descriptions(content, {"mrt_report": {"month": "The month."}})


def test_reads_names_types_and_references():
    assert sql_tables(SQL) == {
        "user": [
            Column("id", "uuid"),
            Column("boss", "uuid", "may be empty, → user.id"),
            Column("amount", "numeric(12, 2)"),
            Column("tags", "text[]", "may be empty"),
        ]
    }


def test_the_real_schema_is_read_completely():
    tables = sql_tables(APP_SCHEMA.read_text("utf-8"))
    assert set(TABLES) <= set(tables)
    assert len(tables["employee"]) == 46
    assert len(tables["benefit"]) == 46


# ---------------------------------------------------------------------- the run log and what was added to it
def test_tables_and_columns_that_came_later_are_read():
    tables = {"job_run": [Column("id", "bigint")]}
    sql = """
-- Not a change: ALTER TABLE job_run DROP COLUMN id;
CREATE INDEX IF NOT EXISTS job_run_name ON job_run (id);
CREATE TABLE IF NOT EXISTS note (
    name text PRIMARY KEY,   -- which one
    text text
);
ALTER TABLE job_run
    ADD COLUMN IF NOT EXISTS host text NOT NULL DEFAULT 'laptop',
    ADD COLUMN cost numeric(12, 2),
    ADD CONSTRAINT not_free CHECK (cost > 0);
"""
    apply_change(tables, "0002_more.sql", sql)
    assert tables == {
        "job_run": [
            Column("id", "bigint"),
            Column("host", "text"),
            Column("cost", "numeric(12, 2)", "may be empty"),
        ],
        "note": [Column("name", "text"), Column("text", "text", "may be empty")],
    }


@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE job_run;",
        "ALTER TABLE job_run RENAME COLUMN id TO number;",
        "ALTER TABLE job_run ADD COLUMN a text, DROP COLUMN id;",
        "CREATE TABLE note (name text PRIMARY KEY);",
    ],
)
def test_a_change_that_cannot_be_read_stops_the_program(sql):
    """Otherwise the dictionary would be wrong, and say that it is up to date."""
    with pytest.raises(SystemExit, match="0002_more"):
        apply_change({"job_run": [Column("id", "bigint")]}, "0002_more.sql", sql)


def test_the_real_run_log_is_read_completely():
    tables = ops_tables(OPS)
    assert {"job_run", "platform_state", "schema_change", "business_figure", "label"} <= set(tables)
    assert [c.name for c in tables["schema_change"]] == ["name", "done_at"]
    assert all(tables.values())


def test_the_most_specific_description_wins(descriptions):
    assert descriptions.column("t", "id") == "Its own meaning."
    assert descriptions.column("other", "id") == "Unique identifier."
    assert descriptions.column("other", "age_31") == "Price at age 31."
    assert descriptions.column("mrt_report", "month") == "The month."


def test_reports_columns_without_and_descriptions_without_column(descriptions):
    descriptions.column("t", "id")
    assert descriptions.column("t", "surprise") == ""
    assert descriptions.missing == ["t.surprise"]
    assert descriptions.unused() == ["t.gone"]


def test_our_own_bookkeeping_columns_are_explained_once_not_per_table():
    text = "gold\tplans\tplan_id\tvarchar\ngold\tplans\t_updated_at\ttimestamp(6) with time zone\n"
    assert lake_tables(text) == {("gold", "plans"): [Column("plan_id", "text")]}


# ---------------------------------------------------------------------- the copy of the lakehouse's columns
COMPLETE = {("gold", table): [Column("id", "text")] for table in LAKE_KEYS}


def test_a_report_that_is_missing_is_noticed():
    """It used to be absent from the document, and nobody saw it."""
    assert missing_or_unknown(COMPLETE, {}) == []
    without = {key: columns for key, columns in COMPLETE.items() if key[1] != "mrt_affordability_report"}
    assert missing_or_unknown(without, {}) == ["mrt_affordability_report isn't in lake_columns.tsv"]


def test_a_new_table_and_a_new_column_are_noticed():
    new_table = {**COMPLETE, ("reports", "mrt_new"): [Column("id", "text")]}
    assert missing_or_unknown(new_table, {}) == ["mrt_new has no key in LAKE_KEYS"]
    # Described in dbt, but the copy was made before the column existed
    described = {"mrt_affordability_report": {"id": "The key.", "can_be_fined": "Is there a fine?"}}
    assert missing_or_unknown(COMPLETE, described) == [
        "mrt_affordability_report.can_be_fined isn't in lake_columns.tsv"
    ]


def test_what_a_windows_shell_adds_is_taken_off():
    assert saved_from("\ufeffgold\tplans\tid\tvarchar\r\n\r\ngold\tplans\tyear\tinteger\r\n") == (
        "gold\tplans\tid\tvarchar\ngold\tplans\tyear\tinteger\n"
    )


@pytest.mark.parametrize("answer", ["", "Error: connection refused\n", "gold\tplans\tid\n"])
def test_an_error_of_trino_is_not_saved(monkeypatch, tmp_path, answer):
    copy = tmp_path / "lake_columns.tsv"
    copy.write_text("what we had\n")
    monkeypatch.setattr(dictionary, "LAKE_COLUMNS", copy)
    monkeypatch.setattr("sys.stdin", io.StringIO(answer))
    monkeypatch.setattr("sys.argv", ["data_dictionary", "--refresh"])
    with pytest.raises(SystemExit, match="nothing was saved"):
        dictionary.main()
    assert copy.read_text() == "what we had\n"


def test_an_incomplete_lakehouse_is_not_saved(monkeypatch, tmp_path, capsys):
    """Asked before the reports were built, Trino gives a good answer without them."""
    copy = tmp_path / "lake_columns.tsv"
    copy.write_text("what we had\n")
    monkeypatch.setattr(dictionary, "LAKE_COLUMNS", copy)
    monkeypatch.setattr("sys.stdin", io.StringIO("gold\tmedical_plans\tplan_id\tvarchar\n"))
    monkeypatch.setattr("sys.argv", ["data_dictionary", "--refresh"])
    assert dictionary.main() == 1
    assert "mrt_business_figures isn't in lake_columns.tsv" in capsys.readouterr().out
    assert copy.read_text() == "what we had\n"
