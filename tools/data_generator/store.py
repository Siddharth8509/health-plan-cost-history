"""A tiny in-memory database with a clock.

Everything that happens in the simulated HR application is an action on a calendar. Actions run in time order,
so a later one always sees what the earlier ones did, just as in a real application. The store remembers each
row as it was first created and every change after that.
"""

from __future__ import annotations

import heapq
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from src.sources.hr.tables import PRIMARY_KEYS, TABLES
from src.utils.settings import BUSINESS_TIME_ZONE

Row = dict[str, Any]
Key = tuple[Any, ...]


@dataclass(frozen=True)
class ChangeRecord:
    at: datetime
    table: str
    op: str  # U or D
    key: Key
    values: Row


def read_columns(schema_sql: Path) -> dict[str, dict[str, str]]:
    """Column names and types of every table, read from the application's own definition file."""
    text = re.sub(r"--.*", "", schema_sql.read_text(encoding="utf-8"))
    tables: dict[str, dict[str, str]] = {}
    for name, body in re.findall(r'CREATE TABLE "?([\w.]+)"? \((.*?)\n\);', text, re.S):
        columns = {}
        for line in body.splitlines():
            found = re.match(r'\s{4}"?(\w+)"?\s+([a-z]\w*(?: precision)?(?:\([\d, ]+\))?(?:\[\])?)', line)
            if found and found[1] not in ("UNIQUE", "PRIMARY", "FOREIGN", "REFERENCES"):
                columns[found[1]] = found[2]
        tables[name] = columns
    return {t: tables[t] for t in TABLES}


class Store:
    def __init__(self, columns: dict[str, dict[str, str]], end: datetime) -> None:
        self.columns = columns
        self.end = end
        self.now: datetime
        self.current: dict[str, dict[Key, Row]] = {t: {} for t in TABLES}
        self.created: dict[str, list[tuple[datetime, Row]]] = {t: [] for t in TABLES}
        self.changes: list[ChangeRecord] = []
        self._calendar: list[tuple[datetime, int, Callable[..., object], tuple[Any, ...]]] = []
        self._count = 0

    @property
    def today(self) -> date:
        """The day where the employers are. Many people choose in the evening, when it is tomorrow already in UTC."""
        return self.day_of(self.now)

    @staticmethod
    def day_of(moment: datetime) -> date:
        return moment.astimezone(ZoneInfo(BUSINESS_TIME_ZONE)).date()

    @staticmethod
    def midnight(day: date) -> datetime:
        """The moment that day begins where the employers are: 6:00 UTC, or 5:00 in summer."""
        return datetime.combine(day, time(), ZoneInfo(BUSINESS_TIME_ZONE)).astimezone(timezone.utc)

    # ------------------------------------------------------------------ calendar
    def schedule(self, moment: datetime, action: Callable[..., object], *args: Any) -> None:
        now = getattr(self, "now", None)
        if now and moment < now:
            raise ValueError(f"Can't plan something for {moment}: it is already {now}")
        self._count += 1
        heapq.heappush(self._calendar, (moment, self._count, action, args))

    def run(self) -> None:
        while self._calendar and self._calendar[0][0] < self.end:
            self.now, _, action, args = heapq.heappop(self._calendar)
            action(*args)

    # ------------------------------------------------------------------ rows
    @staticmethod
    def key_of(table: str, row: Row) -> Key:
        return tuple(row[c] for c in PRIMARY_KEYS[table])

    def insert(self, table: str, **values: Any) -> Row:
        columns = self.columns[table]
        if unknown := values.keys() - columns.keys():
            raise KeyError(f"{table} has no column {sorted(unknown)}")
        row = {c: values.get(c) for c in columns}
        for stamp in ("created_at", "updated_at"):
            if stamp in columns:
                row[stamp] = self.now
        key = self.key_of(table, row)
        if key in self.current[table]:
            raise ValueError(f"{table}: {key} exists already")
        self.current[table][key] = row
        self.created[table].append((self.now, dict(row)))
        return row

    def update(self, table: str, row: Row, **values: Any) -> bool:
        """Changes a row in place. Writing the same values again is not a change."""
        different = {c: v for c, v in values.items() if row[c] != v}
        if not different:
            return False
        if "updated_at" in self.columns[table]:
            different["updated_at"] = self.now
        row.update(different)
        self.changes.append(ChangeRecord(self.now, table, "U", self.key_of(table, row), different))
        return True

    def delete(self, table: str, row: Row) -> None:
        key = self.key_of(table, row)
        del self.current[table][key]
        self.changes.append(ChangeRecord(self.now, table, "D", key, {}))
