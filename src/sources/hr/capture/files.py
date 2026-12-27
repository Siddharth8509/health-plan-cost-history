"""Turns database changes into Parquet files, modelled on the ones AWS DMS writes. They are alike, not the same:
docs/aws-and-vm.md lists the differences.

    hr/app/<table>/LOAD00000001.parquet           one full copy of the table
    hr/app/<table>/2026/12/26/20261226-...parquet  the changes after it

Live capture, the history loader and a resync all write through this module, so their files are identical.
"""

from __future__ import annotations

import io
import json
import math
import re
import tempfile
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, BinaryIO

import pyarrow as pa
import pyarrow.parquet as pq

from src.sources.hr.personal import coder
from src.sources.hr.tables import PRIMARY_KEYS, SCHEMA
from src.utils import object_store
from src.utils.run_log import record_rejected

PREFIX = f"hr/{SCHEMA}"
UTC_TIME = pa.timestamp("us", tz="UTC")
META_FIELDS = [
    pa.field("Op", pa.string()),
    pa.field("dms_timestamp", UTC_TIME),
    pa.field("dms_change_seq", pa.string()),
    pa.field("dms_stream_position", pa.string()),
]


@dataclass(slots=True)
class Change:
    """One insert (I), update (U) or delete (D). For a delete, `values` is the row as it was."""

    op: str
    committed_at: datetime
    log_position: int  # see `place`
    counter: int
    values: Mapping[str, Any]

    @property
    def change_seq(self) -> str:
        return change_seq(self.log_position, self.counter)


def change_seq(log_position: int, counter: int) -> str:
    """Sorts as text in the exact order the database committed: 20 digits of position, 10 of counter."""
    return f"{log_position:020d}{counter:010d}"


def place(generation: int, log_position: int) -> int:
    """Where a change stands among all changes, also those from another database server.

    A server counts its log in bytes, and a new server starts low again. So the generation comes first: 4 of the 20
    digits of a position. It is 0 until the first resync, so then the place is simply the log position.
    """
    if not (0 <= generation < 10**4 and 0 <= log_position < 10**16):
        raise ValueError(f"No change number for generation {generation} and log position {log_position}")
    return generation * 10**16 + log_position


def arrow_type(pg_type: str) -> pa.DataType:
    """The file type for a Postgres type. Arrays, enums, JSON and UUIDs travel as text."""
    t = pg_type.lower()
    if t.endswith("[]"):
        return pa.string()
    if t.startswith("numeric"):
        size = re.search(r"\((\d+),\s*(\d+)\)", t)
        return pa.decimal128(int(size[1]), int(size[2])) if size else pa.decimal128(38, 10)
    if t.startswith("timestamp") and "with time zone" in t and "without" not in t:
        return UTC_TIME
    return {
        "bigint": pa.int64(),
        "integer": pa.int32(),
        "smallint": pa.int32(),
        "boolean": pa.bool_(),
        "double precision": pa.float64(),
        "real": pa.float64(),
    }.get(t, pa.string())


def parse_time(value: str | datetime) -> datetime:
    """Reads Postgres text such as '2026-12-26 09:30:00.12+00'. Always returns UTC."""
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    found = re.fullmatch(
        r"(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d)(?:\.(\d{1,6}))?(Z|[+-]\d\d(?::?\d\d)?)?", value.strip()
    )
    if not found:
        raise ValueError(f"Not a timestamp: {value!r}")
    moment, fraction, zone = found.groups()
    zone = "+00:00" if zone in (None, "Z") else zone.replace(":", "")
    if len(zone) == 3:
        zone += "00"
    text = f"{moment.replace('T', ' ')}.{(fraction or '0').ljust(6, '0')}{zone.replace(':', '')}"
    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S.%f%z").astimezone(timezone.utc)


def _finite(value: Any) -> float:
    """The change log leaves NaN and infinity out, a copy has them. So both leave them empty, and a copy reports it."""
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Not a number")
    return number


def _converter(pg_type: str) -> Callable[[Any], Any]:
    """Makes the same value of what the change log says and of what a copy reads. They differ in two types of text."""
    t, kind = pg_type.lower(), arrow_type(pg_type)
    if t.startswith(("character(", "bpchar")):
        return lambda v: str(v).rstrip(" ")
    if t == "bytea":
        return lambda v: "\\x" + str(v).removeprefix("\\x")
    if pa.types.is_timestamp(kind):
        return parse_time
    if pa.types.is_decimal(kind):
        return lambda v: Decimal(str(v))
    if pa.types.is_floating(kind):
        return _finite
    if pa.types.is_string(kind):
        return lambda v: v if isinstance(v, str) else str(v)
    return lambda v: v


class Refused:
    """Values that fit in no file: how many per column, and the first record of each as an example."""

    def __init__(self) -> None:
        self.count: Counter[str] = Counter()
        self.example: dict[str, Change] = {}

    def add(self, column: str, change: Change) -> None:
        self.count[column] += 1
        self.example.setdefault(column, change)


def _way_in(table: str, name: str, pg_type: str, pii_key: bytes) -> tuple[pa.DataType, Callable[[Any], Any]]:
    """The file type of a column, and what makes a value of Postgres fit it. A code is always text."""
    convert = _converter(pg_type)
    if code := coder(table, name, pg_type):
        return pa.string(), lambda v: code(convert(v), pii_key)
    return arrow_type(pg_type), convert


def _column(
    name: str,
    kind: pa.DataType,
    convert: Callable[[Any], Any],
    changes: list[Change],
    refused: Refused | None,
) -> pa.Array:
    def values(some: list[Change]) -> pa.Array:
        found = (c.values.get(name) for c in some)
        return pa.array([None if v is None else convert(v) for v in found], kind)

    try:
        return values(changes)
    except (ValueError, TypeError, ArithmeticError):
        if refused is None:
            raise
    # At least one value doesn't fit. Going one by one is slow, but it finds out which.
    kept: list[Any] = []
    for change in changes:
        try:
            kept.append(values([change])[0].as_py())
        except (ValueError, TypeError, ArithmeticError):
            kept.append(None)
            refused.add(name, change)
    return pa.array(kept, kind)


def write_parquet(
    target: BinaryIO,
    table: str,
    parts: Iterable[list[Change]],
    pg_types: Mapping[str, str],
    pii_key: bytes,
    refused: Refused | None = None,
    notes: Mapping[str, str] | None = None,
) -> int:
    """Writes one file and returns its number of rows. Only one part at a time is in memory.

    Columns are the four of DMS, then the table's own, in their original order. A value that doesn't fit its column is
    an error; with `refused`, it is left empty and added there. `notes` are facts about the file itself. They travel
    along even when it has no rows.
    """
    ways = {name: _way_in(table, name, t, pii_key) for name, t in pg_types.items()}
    fields = [*META_FIELDS, *(pa.field(name, kind) for name, (kind, _) in ways.items())]
    schema = pa.schema(fields, metadata=dict(notes or {}))
    count = 0
    with pq.ParquetWriter(target, schema, compression="zstd") as writer:
        for changes in parts:
            arrays: list[pa.Array] = [
                pa.array([c.op for c in changes], pa.string()),
                pa.array([c.committed_at for c in changes], UTC_TIME),
                pa.array([c.change_seq for c in changes], pa.string()),
                pa.array([f"{c.log_position:020d}" for c in changes], pa.string()),
                *(_column(name, *way, changes, refused) for name, way in ways.items()),
            ]
            writer.write_table(pa.Table.from_arrays(arrays, schema=schema))
            count += len(changes)
    return count


def to_parquet(
    table: str,
    changes: list[Change],
    pg_types: Mapping[str, str],
    pii_key: bytes,
    refused: Refused | None = None,
    notes: Mapping[str, str] | None = None,
) -> bytes:
    """The same, in memory."""
    buffer = io.BytesIO()
    write_parquet(buffer, table, [changes], pg_types, pii_key, refused, notes)
    return buffer.getvalue()


def store(
    key: str,
    table: str,
    parts: Iterable[list[Change]],
    pg_types: Mapping[str, str],
    pii_key: bytes,
    notes: Mapping[str, str] | None = None,
) -> int:
    """Stores one file and returns its number of rows. One odd value (the moment 'infinity', say) must not stop every
    change after it, so it is left empty and reported. The example names the record, never the value."""
    refused = Refused()
    with tempfile.TemporaryFile() as file:
        rows = write_parquet(file, table, parts, pg_types, pii_key, refused, notes)
        file.seek(0)
        object_store.put(key, file)
    for name, count in refused.count.items():
        record = {k: refused.example[name].values.get(k) for k in PRIMARY_KEYS[table]}
        reason = f"{name}: a value that doesn't fit {pg_types[name]}, left empty"
        record_rejected("hr_history", table, reason, count, json.dumps(record, default=str))
    return rows


def copy_notes(position: int, copied_at: datetime) -> dict[str, str]:
    """What a full copy says about itself: an empty table has no rows to say it."""
    return {"copy_position": f"{position:020d}", "copied_at": copied_at.astimezone(timezone.utc).isoformat()}


def read_copy_notes(content: bytes) -> tuple[str, datetime]:
    """The position and the moment of a full copy, from the file itself."""
    notes = pq.read_schema(io.BytesIO(content)).metadata or {}
    if b"copy_position" not in notes:
        raise ValueError("This full copy has no rows and doesn't say when it was made")
    return notes[b"copy_position"].decode(), datetime.fromisoformat(notes[b"copied_at"].decode())


def load_key(table: str, number: int = 1) -> str:
    return f"{PREFIX}/{table}/LOAD{number:08d}.parquet"


def change_key(table: str, written_at: datetime) -> str:
    t = written_at.astimezone(timezone.utc)
    return f"{PREFIX}/{table}/{t:%Y/%m/%d}/{t:%Y%m%d-%H%M%S%f}.parquet"
