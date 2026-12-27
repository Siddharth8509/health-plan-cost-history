"""Loads the two workbooks: a year of history for the lake, and today's state for the HR database.

    python -m src.sources.hr.load_history prepare

1. Every record as it stood at the end of 2025 becomes one full-load file per table.
2. Every later insert, update and delete becomes a dated change file, exactly as live capture writes them.
3. Postgres gets the final state, and capture gets its starting point right after it.
4. The vendor's three deliveries become CSV files.

The change numbers of the history are 1, 2, 3 and so on. Real log positions start in the tens of millions, so a
live change always sorts after the history.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import sys
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from python_calamine import CalamineWorkbook

from src.sources.hr.capture.files import Change, change_key, load_key, parse_time, to_parquet
from src.sources.hr.capture.service import SLOT
from src.sources.hr.tables import PRIMARY_KEYS, SCHEMA, TABLES
from src.sources.plan_feed.schema import FILES
from src.utils import object_store, settings
from src.utils.postgres import connection, query
from src.utils.run_log import get_state, set_state

log = logging.getLogger("load_history")
HISTORY_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
# The dates the replay stops at (see src/dags/dag_load_history.py) must be the last day of a file.
REPLAY_STOPS = (date(2026, 5, 31), date(2026, 10, 14), date(2026, 12, 15))
MARITAL_STATUS_ADDED = date(2026, 9, 1)
CORRECTED_DELIVERY = date(2026, 6, 1)
DELIVERIES = {2026: date(2025, 10, 15), 2027: date(2026, 10, 15)}
Row = dict[str, Any]


@dataclass(frozen=True)
class Event:
    at: datetime
    op: str
    table: str
    key: tuple[Any, ...]
    values: Row  # a whole row for an insert, only the changed columns for an update


# ---------------------------------------------------------------------- reading the workbook
def typed(value: Any, pg_type: str) -> Any:
    """Excel only knows text, numbers and booleans. Gives a cell the type its column has in Postgres."""
    if value is None or value == "":
        return None
    if pg_type in ("integer", "smallint", "bigint"):
        return int(value)
    if pg_type.startswith("numeric"):
        return Decimal(str(value)).quantize(Decimal("0.01"))
    if pg_type == "double precision":
        return float(value)
    if pg_type == "boolean":
        return bool(value)
    if pg_type.startswith("timestamp"):
        return parse_time(value)
    return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)


def sheet(book: CalamineWorkbook, name: str) -> list[Row]:
    """The rows of a sheet by column name."""
    header, *rows = book.get_sheet_by_name(name).to_python()
    names = [str(h) for h in header]
    return [dict(zip(names, row, strict=True)) for row in rows]


def read_events(workbook: Path, types: Mapping[str, Mapping[str, str]]) -> list[Event]:
    """All inserts, updates and deletes in the order in which they happened."""
    book = CalamineWorkbook.from_path(str(workbook))
    ordered: list[tuple[datetime, int, int, Event]] = []
    for number, table in enumerate(TABLES):
        for cells in sheet(book, table):
            moment = parse_time(cells.pop("_created_at", None) or cells["created_at"])
            values = {c: typed(cells[c], t) for c, t in types[table].items()}
            key = tuple(values[k] for k in PRIMARY_KEYS[table])
            ordered.append((moment, 0, number, Event(moment, "I", table, key, values)))
    for c in sheet(book, "changes"):
        table, moment, keys = c["table_name"], parse_time(c["changed_at"]), json.loads(c["row_key"])
        key = tuple(keys[k] for k in PRIMARY_KEYS[table])
        values = {n: typed(v, types[table][n]) for n, v in json.loads(c["new_values"] or "{}").items()}
        ordered.append((moment, 1, int(c["change_no"]), Event(moment, c["operation"], table, key, values)))
    ordered.sort(key=lambda e: e[:3])
    return [e[3] for e in ordered]


# ---------------------------------------------------------------------- turning events into files
def file_days(last: date) -> list[date]:
    """One file per table and week, with extra breaks where the replay stops or a column was added."""
    sundays = [date(2026, 1, 4) + timedelta(weeks=i) for i in range(60)]
    breaks = {*sundays, *REPLAY_STOPS, MARITAL_STATUS_ADDED - timedelta(days=1), last}
    return sorted(d for d in breaks if d <= last)


def mishap(event_number: int) -> str | None:
    """Real deliveries are not perfect: about 1 in 200 changes arrives twice, and 1 in 300 a file late."""
    chance = int(hashlib.sha256(str(event_number).encode()).hexdigest()[:8], 16) % 600
    return "twice" if chance < 3 else "late" if chance < 5 else None


@dataclass
class History:
    first: dict[str, list[Change]]  # one full copy per table
    later: dict[tuple[str, date], list[Change]]  # table and file date -> changes
    final: dict[str, dict[tuple[Any, ...], Row]]


def build_history(events: Iterable[Event]) -> History:
    state: dict[str, dict[tuple[Any, ...], Row]] = {t: {} for t in TABLES}
    first: dict[str, list[Change]] = {}
    later: dict[tuple[str, date], list[Change]] = defaultdict(list)
    events = list(events)
    days = file_days(max(REPLAY_STOPS[-1], events[-1].at.date()))

    def full_copy() -> None:
        for table, rows in state.items():
            first[table] = [
                Change("I", HISTORY_START, 0, i, dict(row)) for i, row in enumerate(rows.values(), 1)
            ]

    for number, event in enumerate(events, 1):
        if event.at >= HISTORY_START and not first:
            full_copy()
        rows = state[event.table]
        if event.op == "I":
            rows[event.key] = after = dict(event.values)
        elif event.op == "U":
            after = rows[event.key] = {**rows[event.key], **event.values}
        else:
            after = rows.pop(event.key)
        if event.at < HISTORY_START:
            continue
        change = Change(event.op, event.at, number, 1, after)
        slot = bisect_left(days, event.at.date())
        trouble = mishap(number) if slot + 1 < len(days) else None
        if trouble != "late":
            later[event.table, days[slot]].append(change)
        if trouble:
            later[event.table, days[slot + 1]].append(change)
    if not first:
        full_copy()
    return History(first, dict(later), state)


def columns_on(day: date, table: str, types: Mapping[str, str]) -> dict[str, str]:
    """The columns the application had on that day."""
    if table == "employee" and day < MARITAL_STATUS_ADDED:
        return {c: t for c, t in types.items() if c != "marital_status"}
    return dict(types)


def hr_files(
    history: History, types: Mapping[str, Mapping[str, str]], pii_key: bytes
) -> Iterator[tuple[str, Any]]:
    """Pairs of (path, function that builds the content), so the work can be spread over threads."""
    for table, changes in history.first.items():
        columns = columns_on(HISTORY_START.date(), table, types[table])
        if changes:
            yield load_key(table), lambda n=table, c=changes, t=columns: to_parquet(n, c, t, pii_key)
    for (table, day), changes in history.later.items():
        written = datetime(day.year, day.month, day.day, 23, 59, 59, tzinfo=timezone.utc)
        columns = columns_on(day, table, types[table])
        yield change_key(table, written), lambda n=table, c=changes, t=columns: to_parquet(n, c, t, pii_key)


# ---------------------------------------------------------------------- the vendor's deliveries
def as_text(value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:.4f}".rstrip("0").rstrip(".")
    return str(value)


def plan_files(workbook: Path) -> Iterator[tuple[str, bytes]]:
    """Three deliveries: 2026 plans, the corrected 2026 plans, and 2027 plans. Always complete files."""
    book = CalamineWorkbook.from_path(str(workbook))
    sheets: dict[str, dict[tuple[str, int], list[Row]]] = {}
    for name in FILES:
        grouped: dict[tuple[str, int], list[Row]] = defaultdict(list)
        for cells in sheet(book, name):
            grouped[cells.pop("state"), int(cells.pop("year"))].append(cells)
        sheets[name] = grouped
    corrections = sheet(book, "plan_corrections")
    withdrawn = {(c["state"], c["plan_id"]) for c in corrections if c["change"] == "WITHDRAWN"}
    corrected: dict[tuple[str, str], Row] = defaultdict(dict)
    for c in corrections:
        if c["change"] == "CORRECTED":
            corrected[c["state"], c["plan_id"]][c["column_name"]] = c["new_value"]

    for name, columns in FILES.items():
        for (state, year), rows in sheets[name].items():
            yield plan_file(DELIVERIES[year], year, state, name), to_csv(columns, rows)
            if year != 2026:
                continue
            second = []
            for row in rows:
                plan = row.get("id") if name == "plans" else row.get("plan_id")
                if (state, plan) in withdrawn:
                    continue
                fixes = corrected.get((state, str(plan))) if name == "plans" else None
                second.append(
                    {**row, **fixes, "updated_at": f"{CORRECTED_DELIVERY}T06:00:00Z"} if fixes else row
                )
            yield plan_file(CORRECTED_DELIVERY, year, state, name), to_csv(columns, second)


def plan_file(delivered: date, year: int, state: str, name: str) -> str:
    return f"plan_feed/{delivered}/{year}/{state}/{name}.csv"


def to_csv(columns: Sequence[str], rows: Iterable[Row]) -> bytes:
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows([as_text(row.get(c)) for c in columns] for row in rows)
    return text.getvalue().encode()


# ---------------------------------------------------------------------- the HR database
def column_types() -> dict[str, dict[str, str]]:
    rows = query(
        settings.source_db("hr_admin"),
        """SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod)
           FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
           ORDER BY c.relname, a.attnum""",
        (SCHEMA,),
    )
    types: dict[str, dict[str, str]] = {t: {} for t in TABLES}
    for table, column, pg_type in rows:
        types[table][column] = pg_type
    return types


def fill_database(
    final: Mapping[str, Mapping[tuple[Any, ...], Row]], types: Mapping[str, Mapping[str, str]]
) -> None:
    """All tables in one transaction: the database has everything or nothing."""
    with connection(settings.source_db("hr_admin")) as conn, conn.cursor() as cur:
        cur.execute("TRUNCATE " + ", ".join(f'app."{t}"' for t in TABLES))
        for table in TABLES:
            columns = list(types[table])
            text = io.StringIO()
            writer = csv.writer(text, lineterminator="\n")
            for row in final[table].values():
                writer.writerow([r"\N" if row[c] is None else row[c] for c in columns])
            text.seek(0)
            names = ", ".join(f'"{c}"' for c in columns)
            cur.copy_expert(f"COPY app.\"{table}\" ({names}) FROM STDIN WITH (FORMAT csv, NULL '\\N')", text)
    with connection(settings.source_db("hr_admin"), autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("ANALYZE")
        cur.execute(
            "SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots WHERE slot_name = %s",
            (SLOT,),
        )
        cur.execute("SELECT pg_create_logical_replication_slot(%s, 'wal2json')", (SLOT,))


def upload(files: Iterable[tuple[str, Any]]) -> int:
    def one(item: tuple[str, Any]) -> None:
        key, content = item
        object_store.put(key, content() if callable(content) else content)

    with ThreadPoolExecutor(8) as pool:
        return sum(1 for _ in pool.map(one, files))


def prepare(folder: Path) -> None:
    again = "To start again from nothing: run.cmd reset, then up and load-history."
    if get_state("history_loaded"):
        log.info("The history is already loaded, and the regular updates are running. %s", again)
        return
    if get_state("source_loaded"):
        log.info(
            "The files and the HR database are already in place, so this step is done. The history itself isn't loaded yet: "
            "run.cmd load-history plays it in Airflow, and skips the files that an earlier attempt has loaded. %s",
            again,
        )
        return
    types = column_types()
    events = read_events(folder / "hr_app.xlsx", types)
    log.info("%d events read from the workbook", len(events))
    history = build_history(events)
    for prefix in ("hr/", "plan_feed/"):
        object_store.delete_prefix(prefix)
    log.info("%d HR files stored", upload(hr_files(history, types, settings.pii_hash_key())))
    log.info("%d vendor files stored", upload(plan_files(folder / "plan_feed.xlsx")))
    fill_database(history.final, types)
    set_state("source_loaded", datetime.now(timezone.utc).isoformat())
    log.info("HR database filled: %d rows. Capture can start.", sum(len(r) for r in history.final.values()))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if sys.argv[1:2] != ["prepare"]:
        sys.exit(__doc__)
    prepare(Path(sys.argv[2]) if len(sys.argv) > 2 else Path("data/excel"))
