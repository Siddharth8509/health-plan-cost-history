"""The checks must notice a mistake. Each test breaks something on purpose."""

from __future__ import annotations

import io
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pyspark.sql import SparkSession

from src.quality import job_check_scd2, job_compare_source
from src.quality.job_check_scd2 import RULES, broken_versions
from src.quality.job_compare_source import LOGGED, differences, history_differences, in_lake_types
from src.sources.hr import personal
from src.sources.hr.capture.files import Change, to_parquet
from src.utils.object_store import StoredFile
from src.utils.run_log import Counts

pytestmark = pytest.mark.spark
OPEN = datetime(9999, 12, 31)
VERSION = "id string, _change_seq string, _valid_from timestamp, _valid_to timestamp, _is_active boolean, _is_deleted boolean"


def day(number: int) -> datetime:
    return datetime(2026, 1, number)


@pytest.mark.parametrize(
    ("versions", "broken"),
    [
        ([("1", day(1), day(5), False, False), ("2", day(5), OPEN, True, False)], set()),
        ([("1", day(1), day(5), False, True)], set()),
        ([("1", day(1), day(5), False, True), ("2", day(9), OPEN, True, False)], set()),
        ([("1", day(1), OPEN, True, False), ("2", day(5), OPEN, True, False)],
         {"two_active_versions", "active_but_not_the_last", "overlap"}),
        ([("1", day(1), day(4), False, False), ("2", day(5), OPEN, True, False)], {"gap_without_a_delete"}),
        ([("1", day(1), day(7), False, False), ("2", day(5), OPEN, True, False)], {"overlap"}),
        ([("1", day(5), day(1), False, True)], {"ends_before_it_starts"}),
        ([("1", day(1), day(5), False, False)], {"last_but_neither_active_nor_deleted"}),
        ([("1", day(1), day(5), True, False)], {"active_but_has_an_end"}),
        ([("1", day(1), day(5), False, False), ("1", day(5), OPEN, True, False)], {"same_change_twice"}),
    ],
    ids=["valid", "deleted", "came back", "two active", "gap", "overlap", "backwards", "unfinished", "ended", "twice"],
)  # fmt: skip
def test_each_history_rule(spark: SparkSession, versions: list[tuple], broken: set[str]) -> None:
    found = broken_versions(spark.createDataFrame([("e1", *v) for v in versions], VERSION), ["id"])
    assert {rule for rule in RULES if found[rule]} == broken
    assert (found["checked"], found["records"]) == (len(versions), 1)
    assert bool(found["broken"]) == bool(broken)


def test_comparison_names_the_columns_that_differ(
    spark: SparkSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PII_HASH_KEY", "test-key")
    source = pa.table(
        {
            "id": ["1", "2", "3", "5"],
            "salary": ["100", "200.5", None, "1"],
            "active": ["true", "false", None, "true"],
            "seen_at": ["2026-01-01 10:00:00.123+00"] * 4,
            "updated_at": ["2026-01-01 10:00:00+00"] * 4,
        }
    )
    seen = datetime(2026, 1, 1, 10, 0, 0, 123000)
    gold = spark.createDataFrame(
        [
            ("1", 100.0, True, seen, day(2)),  # equal: a different updated_at alone is no difference
            ("2", 200.0, True, seen, day(1)),
            ("4", 1.0, True, seen, day(1)),
            ("5", 1.0, True, seen, day(1)),
        ],
        "id string, salary double, active boolean, seen_at timestamp, updated_at timestamp",
    )
    types = {"id": "uuid", "salary": "double precision", "active": "boolean"}
    types |= dict.fromkeys(("seen_at", "updated_at"), "timestamp(3) with time zone")
    ours = in_lake_types("employee", spark.createDataFrame(source), gold, types)
    rows = differences(ours, gold, ["id"]).collect()
    assert {r["id"]: r["_differs"] for r in rows} == {
        "2": ["salary", "active"],
        "3": ["(missing in gold)"],
        "4": ["(only in gold)"],
    }


def test_history_is_compared_with_the_version_of_that_moment(spark: SparkSession) -> None:
    names = [c for c in LOGGED if c != "residential_address"]
    text = ", ".join(f"`{c}` string" for c in names)
    entry = "employee_id string, event_timestamp timestamp, _valid_from timestamp, _change_seq string, residential_address string, "
    version = "id string, _change_seq string, _valid_from timestamp, _valid_to timestamp, address string, "
    same = ("x",) * len(names)
    entries = spark.createDataFrame(
        [
            ("e1", day(3), day(3), "1", "New St 1", *same),  # right
            ("e1", day(9), day(9), "2", "Other St 2", *same),  # we missed this one
            ("e2", day(2), day(2), "3", "Elm St 3", *same),  # we never saw this person
            ("e1", datetime(2025, 5, 1), day(1), "0", "Old", *same),  # before our history starts
        ],
        entry + text,
    )
    versions = spark.createDataFrame(
        [("e1", "7", day(1), day(3), "Old", *same), ("e1", "8", day(3), OPEN, "New St 1", *same)],
        version + text,
    )
    assert history_differences(entries, versions) == (3, 2)


def test_an_entry_belongs_to_the_change_it_was_saved_with_also_when_the_clock_jumped_back(
    spark: SparkSession,
) -> None:
    """Our versions never start before the one they replace, but the application's log has the time of the clock."""
    names = [c for c in LOGGED if c != "residential_address"]
    text = ", ".join(f"`{c}` string" for c in names)
    same = ("x",) * len(names)
    first, second = f"{1:020d}", f"{2:020d}"
    entries = spark.createDataFrame(
        [
            ("e1", day(5), day(5), first + "1", "Old", *same),
            ("e1", day(3), day(3), second + "1", "New St 1", *same),
        ],
        "employee_id string, event_timestamp timestamp, _valid_from timestamp, _change_seq string, "
        "residential_address string, " + text,
    )

    def versions(second_address: str) -> Any:
        return spark.createDataFrame(
            [
                ("e1", first + "2", day(5), day(5), "Old", *same),
                ("e1", second + "2", day(5), OPEN, second_address, *same),
            ],
            "id string, _change_seq string, _valid_from timestamp, _valid_to timestamp, address string, "
            + text,
        )

    assert history_differences(entries, versions("New St 1")) == (2, 0)
    assert history_differences(entries, versions("Wrong St 9")) == (2, 1)


# ---------------------------------------------------------------------- the comparison of one table
TABLE = "leave_of_absence"
TYPES = {"id": "uuid", "pay": "numeric(12,4)", "ends_at": "timestamp with time zone", "updated_at": "text"}


class Comparison:
    """The HR database, gold and the bookkeeping between them, as a test wants them."""

    def __init__(self, spark: SparkSession, folder: Any) -> None:
        self.spark, self.folder = spark, folder
        self.source: list[dict[str, str | None]] = []
        self.types = dict(TYPES)
        self.marks: dict[str, int] = {"silver": 0, "gold": 0}
        self.waiting: list[StoredFile] = []
        self.result: dict[str, Any] = {}
        self.columns: dict[str, Any] = {}

    def lake(self, layer: str, rows: list[tuple], columns: str) -> None:
        frame = self.spark.createDataFrame(rows, columns)
        frame.writeTo(f"lakehouse.{layer}.{TABLE}").using("iceberg").createOrReplace()

    def gold(self, *rows: tuple, columns: str = "id string, pay decimal(12,2), ends_at timestamp") -> None:
        self.lake("gold", [(*r, "long ago") for r in rows], f"{columns}, updated_at string")

    def wait_in_file(self, *ids: str) -> None:
        path = self.folder / "waiting.parquet"
        pq.write_table(pa.table({"Op": ["U"] * len(ids), "id": list(ids)}), path)
        self.waiting = [StoredFile("waiting.parquet", "etag", 1)]

    def run(self) -> int:
        return job_compare_source.compare_table(self.spark, TABLE)


@pytest.fixture
def comparison(spark: SparkSession, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    found = Comparison(spark, tmp_path)
    job = job_compare_source

    def read_source(_: str) -> tuple[pa.Table, dict[str, str], int]:
        columns = {c: pa.array([r.get(c) for r in found.source], pa.string()) for c in found.types}
        return pa.table(columns), found.types, 1

    def record_check(
        check: str, table: str, checked: int, failed: int, skipped: int = 0, details: Any = None
    ) -> None:
        result = {"checked": checked, "failed": failed, "skipped": skipped, "details": details}
        setattr(found, {"source_vs_gold": "result", "known_columns": "columns"}[check], result)

    monkeypatch.setattr(job, "read_source", read_source)
    monkeypatch.setattr(job, "record_check", record_check)
    for module in (job, personal):
        monkeypatch.setattr(module, "known_columns", lambda _: frozenset(TYPES))
    monkeypatch.setenv("PII_HASH_KEY", "test-key")
    monkeypatch.setattr(job, "wait_for_capture", lambda *_: True)
    monkeypatch.setattr(job, "get_watermark", lambda _, layer, __: found.marks[layer])
    monkeypatch.setattr(job, "new_files", lambda _: {TABLE: found.waiting} if found.waiting else {})
    monkeypatch.setattr(job.object_store, "spark_path", lambda key="": f"file:{tmp_path}/{key}")
    yield found
    for layer in ("bronze", "silver", "gold"):
        spark.sql(f"DROP TABLE IF EXISTS lakehouse.{layer}.{TABLE}")


def test_a_value_that_gold_has_rounded_is_a_difference(comparison: Any) -> None:
    comparison.source = [{"id": "a", "pay": "519.1251"}, {"id": "b", "pay": "7.5000"}]
    comparison.gold(("a", Decimal("519.13"), None), ("b", Decimal("7.50"), None))
    assert comparison.run() == 1
    assert comparison.result["details"]["examples"] == [{"key": ["a"], "differs": ["pay"]}]


def test_a_source_column_that_gold_does_not_have_is_reported(comparison: Any) -> None:
    comparison.types["shoe_size"] = "integer"
    comparison.source = [{"id": "a", "shoe_size": "43"}, {"id": "b"}]
    comparison.gold(("a", None, None), ("b", None, None))
    assert comparison.run() == 1, "only the record with a value is wrong"
    details = comparison.result["details"]
    assert details["examples"] == [{"key": ["a"], "differs": ["shoe_size"]}]
    assert details["not_in_gold"] == ["shoe_size"]


@pytest.mark.parametrize(
    ("column", "pg_type", "values", "coded"),
    [
        ("spouse_ssn", "text", ["666-12-3456", "unknown", None], True),
        ("itin", "bigint", ["966123456", "966123457", None], True),
        ("reference", "text", ["666123456", "A-17", None], True),
        ("tags", "text[]", ["{98-7654321,x}", "{}", None], True),
        ("nickname", "text", ["Bo", "", None], False),
    ],
)
def test_a_new_column_is_loaded_compared_and_reported(
    comparison: Any, column: str, pg_type: str, values: list, coded: bool
) -> None:
    comparison.types[column] = pg_type
    comparison.source = [{"id": str(n), column: v} for n, v in enumerate(values)]
    changes = [Change("I", day(1), 1, 1, row) for row in comparison.source]
    file = to_parquet(TABLE, changes, {column: pg_type}, b"test-key")
    stored = pq.read_table(io.BytesIO(file))[column].to_pylist()
    comparison.gold(*((str(n), None, None, v) for n, v in enumerate(stored)),
                    columns=f"id string, pay decimal(12,2), ends_at timestamp, {column} string")  # fmt: skip
    assert comparison.run() == 0, "the file and the comparison code the same values"
    assert comparison.columns["failed"] == 1
    assert comparison.columns["details"] == {
        "new": {column: pg_type}, "coded": [column] if coded else [], "gone": [],
    }  # fmt: skip


def test_a_column_that_the_hr_system_no_longer_has_is_reported(comparison: Any) -> None:
    comparison.gold()
    assert comparison.run() == 0
    assert (comparison.columns["failed"], comparison.columns["details"]) == (0, None)
    del comparison.types["pay"]
    assert comparison.run() == 0, "gold keeps what the column had, and that is no mistake"
    assert (comparison.columns["failed"], comparison.columns["details"]["gone"]) == (1, ["pay"])


def test_the_result_says_which_columns_were_left_out(comparison: Any) -> None:
    comparison.source = [{"id": "a", "updated_at": "today"}]
    comparison.gold(("a", None, None))
    assert comparison.run() == 0
    assert comparison.result["details"] == {"columns_compared": 3, "left_out": ["updated_at"]}


def test_a_value_the_lake_can_not_hold_is_a_difference_and_not_a_crash(comparison: Any) -> None:
    comparison.source = [{"id": "a", "ends_at": "infinity"}]
    comparison.gold(("a", None, None))
    assert comparison.run() == 1
    assert comparison.result["details"]["examples"] == [{"key": ["a"], "differs": ["ends_at"]}]


def test_a_record_that_is_left_in_gold_after_its_table_was_emptied_is_found(comparison: Any) -> None:
    comparison.source = []
    comparison.gold(("a", None, None))
    assert comparison.run() == 1
    assert comparison.result["details"]["examples"] == [{"key": ["a"], "differs": ["(only in gold)"]}]


def test_a_change_that_waits_in_a_file_is_not_a_mistake_but_the_others_are(comparison: Any) -> None:
    comparison.source = [{"id": "a", "pay": "2"}, {"id": "b", "pay": "2"}]
    comparison.gold(("a", Decimal(1), None), ("b", Decimal(1), None))
    comparison.wait_in_file("a")
    assert comparison.run() == 1
    assert comparison.result["skipped"] == 1


@pytest.mark.parametrize("layer", ["bronze", "silver"])
def test_a_change_that_is_on_its_way_to_gold_is_not_a_mistake(comparison: Any, layer: str) -> None:
    """The hourly run has just loaded the file, so nothing is waiting any more, but gold doesn't have it yet."""
    comparison.source = [{"id": "a", "pay": "2"}, {"id": "b", "pay": "2"}]
    comparison.gold(("a", Decimal(1), None), ("b", Decimal(1), None))
    comparison.lake(layer, [("a", 8), ("b", 7)], "id string, _batch_id bigint")
    comparison.marks = {"silver": 7 if layer == "bronze" else 8, "gold": 7}
    assert comparison.run() == 1, "b was already in gold, so it really is wrong"
    assert comparison.result["skipped"] == 1


def test_a_table_that_is_on_its_way_to_gold_for_the_first_time_is_not_missing(comparison: Any) -> None:
    comparison.source = [{"id": "a"}]
    comparison.lake("bronze", [("a", 1)], "id string, _batch_id bigint")
    assert comparison.run() == 0
    comparison.marks = {"silver": 1, "gold": 0}
    assert comparison.run() == 1, "silver has read it, and still gold has nothing"


# ---------------------------------------------------------------------- the check of the history
def test_the_daily_check_also_looks_at_tables_without_new_changes(
    spark: SparkSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody who damages a table by hand doesn't change the bookkeeping."""
    checked = []
    monkeypatch.setattr(job_check_scd2, "get_watermark", lambda *_: 5)
    monkeypatch.setattr(job_check_scd2, "set_watermark", lambda *_: None)
    monkeypatch.setattr(job_check_scd2, "record_check", lambda _, table, *__, **___: checked.append(table))
    damaged = [("a", "1", day(1), day(3), False, False), ("a", "2", day(5), OPEN, True, False)]
    table = f"lakehouse.silver.{TABLE}"
    spark.createDataFrame(damaged, VERSION).writeTo(table).using("iceberg").createOrReplace()
    try:
        assert job_check_scd2.check_table(spark, TABLE) == 0
        assert checked == []
        assert job_check_scd2.check_table(spark, TABLE, everything=True) == 1
        assert checked == [TABLE]
    finally:
        spark.sql(f"DROP TABLE {table}")


def test_a_failed_comparison_says_where_to_look(spark: SparkSession, monkeypatch: pytest.MonkeyPatch) -> None:
    @contextmanager
    def job_run(*_: str) -> Any:
        yield Counts()

    monkeypatch.setattr("sys.argv", ["job", "--tables", "agent"])
    monkeypatch.setattr(job_compare_source, "job_run", job_run)
    monkeypatch.setattr(job_compare_source.spark_utils, "session", lambda _: spark)
    monkeypatch.setattr(job_compare_source, "compare_table", lambda *_: 3)
    with pytest.raises(RuntimeError, match=r"3 records differ.*the page Accuracy"):
        job_compare_source.main()
