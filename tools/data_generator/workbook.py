"""Writes the two Excel workbooks, one sheet per table or vendor file."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import xlsxwriter

from src.sources.hr.tables import PRIMARY_KEYS, TABLES
from src.sources.plan_feed.schema import FILES
from tools.data_generator.simulation import World

CORRECTION_COLUMNS = ("state", "year", "plan_id", "change", "column_name", "old_value", "new_value", "note")
CHANGE_COLUMNS = ("change_no", "changed_at", "table_name", "operation", "row_key", "new_values")


def as_cell(value: Any) -> Any:
    """Times are text to the millisecond, because Excel's own dates would round them."""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S.") + f"{value.microsecond // 1000:03d}+00"
    if isinstance(value, (list, tuple)):
        return "{" + ",".join(str(v) for v in value) + "}"
    return value


class Workbook:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.book = xlsxwriter.Workbook(
            str(path),
            {
                "constant_memory": True,
                "strings_to_numbers": False,
                "strings_to_formulas": False,
                "strings_to_urls": False,
            },
        )
        self.header = self.book.add_format(
            {"bold": True, "font_color": "white", "bg_color": "#1F4E79", "border": 1}
        )
        self.text = self.book.add_format({"text_wrap": True, "valign": "top"})

    def notes(self, lines: Sequence[tuple[str, str]]) -> None:
        sheet = self.book.add_worksheet("read_me")
        sheet.set_column(0, 0, 30)
        sheet.set_column(1, 1, 110)
        for i, (left, right) in enumerate(lines):
            sheet.write_row(i, 0, (left, right), self.header if i == 0 else self.text)

    def sheet(self, name: str, columns: Sequence[str], rows: Iterable[Sequence[Any]]) -> int:
        sheet = self.book.add_worksheet(name)
        sheet.freeze_panes(1, 1)
        for i, column in enumerate(columns):
            sheet.set_column(i, i, min(38, max(12, len(column) + 3)))
        sheet.write_row(0, 0, columns, self.header)
        count = 0
        for count, row in enumerate(rows, 1):
            for i, value in enumerate(row):
                value = as_cell(value)
                if value is None:
                    continue
                if isinstance(value, bool):
                    sheet.write_boolean(count, i, value)
                elif isinstance(value, (int, float)):
                    sheet.write_number(count, i, value)
                else:
                    sheet.write_string(count, i, str(value))
        sheet.autofilter(0, 0, max(1, count), len(columns) - 1)
        return count

    def close(self) -> None:
        self.book.close()


def write_hr(world: World, path: Path) -> dict[str, int]:
    store, book = world.store, Workbook(path)
    book.notes(
        [
            ("Sheet", "What it holds"),
            ("one sheet per table", "Every row as it was first created. Column names are those of the HR application."),
            ("changes", "Every later update (U) and delete (D), in order. new_values holds only the columns that changed."),
            ("_created_at", "Only on tables without a creation time of their own. It is not loaded, it only orders the events."),
            ("Synthetic data", "All people and companies are invented. SSNs start with 666, tax IDs with 00 and phone numbers use 555-01, which are never issued."),
            ("Real parts", "ZIP codes, counties and populations: US Census Bureau. Place names: GeoNames (CC BY 4.0)."),
        ]
    )  # fmt: skip
    counts = {}
    for table in TABLES:
        columns = list(store.columns[table])
        extra = [] if "created_at" in columns else ["_created_at"]
        rows = (
            [*(row[c] for c in columns), *([moment] if extra else [])] for moment, row in store.created[table]
        )
        counts[table] = book.sheet(table, columns + extra, rows)

    def change_rows() -> Iterable[Sequence[Any]]:
        for number, c in enumerate(store.changes, 1):
            key = dict(zip(PRIMARY_KEYS[c.table], c.key, strict=True))
            values = json.dumps({k: as_cell(v) for k, v in c.values.items()}) if c.op == "U" else None
            yield number, c.at, c.table, c.op, json.dumps(key), values

    counts["changes"] = book.sheet("changes", CHANGE_COLUMNS, change_rows())
    book.close()
    return counts


def write_plan_feed(world: World, path: Path) -> dict[str, int]:
    feed, book = world.feed, Workbook(path)
    book.notes(
        [
            ("Sheet", "What it holds"),
            ("nine vendor files", "One sheet per file. The vendor sends each file per state and plan year; here they are stacked, with state and year in front."),
            ("plan_corrections", "What the vendor changed in its second delivery of the 2026 files, on 1 June 2026."),
            ("Synthetic data", "Carriers and plans are invented. Average prices match KFF's published figures, and prices by age follow the federal age curve."),
        ]
    )  # fmt: skip
    deliveries = [
        (state, year, feed.files(state, year)) for state in world.settings.states for year in (2026, 2027)
    ]
    counts = {}
    for name, columns in FILES.items():
        rows = (
            [state, year, *(row.get(c) for c in columns)]
            for state, year, files in deliveries
            for row in files[name]
        )
        counts[name] = book.sheet(name, ["state", "year", *columns], rows)
    counts["plan_corrections"] = book.sheet(
        "plan_corrections",
        CORRECTION_COLUMNS,
        ([getattr(c, k) for k in CORRECTION_COLUMNS] for c in feed.corrections),
    )
    book.close()
    return counts
