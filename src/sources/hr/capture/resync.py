"""A new full copy of every table, for when capture lost its place, or the HR database is on another server.

Postgres throws changes away if capture is gone for so long that the log reaches its limit. The changes in
between can't be recovered, but the end result can: this makes a new starting point and copies all tables as they
were at exactly that moment. Bronze then adds a delete for every record that has disappeared.

Stop capture first. `run.cmd resync` does all the steps.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from itertools import count
from typing import Any

import psycopg2
import psycopg2.extensions
import psycopg2.extras

from src.sources.hr.capture.files import PREFIX, Change, copy_notes, load_key, place, store
from src.sources.hr.capture.server import forget_what_was_confirmed, lsn_to_int, next_generation, server_of
from src.sources.hr.capture.service import RESYNC, SLOT, UNFINISHED, tables_without_old_rows
from src.sources.hr.tables import SCHEMA, TABLES
from src.utils import object_store, settings
from src.utils.postgres import connection, execute, query
from src.utils.run_log import set_state
from src.utils.settings import Database

log = logging.getLogger("resync")
ROWS_AT_A_TIME = 5_000  # a wide row takes about 7 KB of memory on its way


def next_load_number() -> int:
    found = [re.search(r"/LOAD(\d+)\.parquet$", f.key) for f in object_store.list_files(f"{PREFIX}/")]
    return max((int(m[1]) for m in found if m), default=0) + 1


def log_complete_old_rows() -> None:
    """A table that is new in the application doesn't write its old rows to the log yet. Capture needs them."""
    for table in tables_without_old_rows():
        # It waits for a table that is in use, but never so long that the application has to wait for us.
        execute(
            settings.source_db("hr_admin"),
            f"SET LOCAL lock_timeout = '10s'; ALTER TABLE {SCHEMA}.\"{table}\" REPLICA IDENTITY FULL",
        )
        log.info("%s now logs its complete old rows", table)


@contextmanager
def only_one() -> Generator[None]:
    """Two at the same moment would take the same number for their files, and the second would throw away the starting
    point of the first. Postgres gives the lock back when this connection ends, also after a crash."""
    with connection(settings.ops_db(), autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (RESYNC,))
        if not cur.fetchone()[0]:
            raise RuntimeError("Another resync is still running. Wait until it is finished")
        yield


def resync(slot: str = SLOT) -> int:
    with only_one():
        return new_full_copy(slot)


def new_full_copy(slot: str) -> int:
    source = settings.source_db("capture")
    existing = query(source, "SELECT active FROM pg_replication_slots WHERE slot_name = %s", (slot,))
    if existing and existing[0][0]:
        raise RuntimeError("Capture is still running. Stop it first: docker compose stop capture")
    log_complete_old_rows()
    number = next_load_number()
    replication = replication_connection(source)
    # From here until the end the old starting point is gone and the new one has no complete copy yet. Capture
    # doesn't start while this note is there, not even when the power fails before the slot can be dropped below.
    set_state(RESYNC, UNFINISHED)
    try:
        with closing(replication):
            forget_what_was_confirmed(slot)
            generation = next_generation(server_of(replication))
            position, snapshot = new_starting_point(replication, slot, bool(existing))
            rows = copy_tables(source, snapshot, place(generation, position), number)
    except BaseException:
        log.error("The copy failed, so its starting point is of no use. Run the resync again.")
        drop_slot(source, slot)
        raise
    set_state(RESYNC, datetime.now(timezone.utc).isoformat())
    log.info("%d rows copied to LOAD%08d files", rows, number)
    return rows


def replication_connection(source: Database) -> Any:
    return psycopg2.connect(
        **source.connect_args(), connection_factory=psycopg2.extras.LogicalReplicationConnection
    )


def new_starting_point(replication: Any, slot: str, replace: bool) -> tuple[int, str]:
    """Returns the last log position before the starting point, and the name of a snapshot that shows the database at
    exactly that moment. The snapshot exists as long as this connection does nothing else.

    The first change after the starting point can have the position that Postgres reports. The copied rows have to stand
    before it, or an old value wins from that change. Records in the log start at multiples of 8, so one less is free.
    """
    with replication.cursor() as cur:
        if replace:
            cur.drop_replication_slot(slot)
        cur.execute(f"CREATE_REPLICATION_SLOT {slot} LOGICAL wal2json EXPORT_SNAPSHOT")
        _, position, snapshot, _ = cur.fetchone()
    log.info("New starting point %s", position)
    return lsn_to_int(position) - 1, snapshot


def drop_slot(source: Database, slot: str) -> None:
    query(
        source,
        "SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots WHERE slot_name = %s",
        (slot,),
    )


def copy_tables(source: Database, snapshot: str, position: int, number: int) -> int:
    """The copy sees the database exactly as it was at the starting point: nothing missed, nothing double."""
    with connection(source) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("SET TRANSACTION SNAPSHOT %s", (snapshot,))
            cur.execute("SET LOCAL TIME ZONE 'UTC'")
            # One moment for all tables, from the clock that also dates the changes.
            cur.execute("SELECT now()")
            copied_at = cur.fetchone()[0]
        return sum(copy_table(conn, table, position, number, copied_at) for table in TABLES)


def copy_table(
    conn: psycopg2.extensions.connection, table: str, position: int, number: int, copied_at: datetime
) -> int:
    """One file per table, also for a large one: a second file would be a second copy, in which all records of the
    first are missing. And also for an empty one, or records from before a TRUNCATE would live on in gold."""
    with conn.cursor() as cur:
        cur.execute(
            """SELECT a.attname, format_type(a.atttypid, a.atttypmod) FROM pg_attribute a
               WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum""",
            (f'{SCHEMA}."{table}"',),
        )
        types = dict(cur.fetchall())
    # Numbers and booleans as they are, everything else as text: the form in which capture receives them.
    plain = {"bigint", "integer", "smallint", "boolean", "double precision", "real"}
    select = ", ".join(f'"{c}"' if t in plain else f'"{c}"::text' for c, t in types.items())
    # A cursor with a name stays in the database, and hands over as many rows as we ask for.
    with conn.cursor(name="full_copy") as cur:
        cur.execute(f'SELECT {select} FROM {SCHEMA}."{table}"')
        parts = read_in_parts(cur, list(types), position, copied_at)
        notes = copy_notes(position, copied_at)
        return store(load_key(table, number), table, parts, types, settings.pii_hash_key(), notes)


def read_in_parts(cur: Any, columns: list[str], position: int, copied_at: datetime) -> Iterator[list[Change]]:
    counter = count(1)
    while rows := cur.fetchmany(ROWS_AT_A_TIME):
        yield [
            Change("I", copied_at, position, next(counter), dict(zip(columns, row, strict=True)))
            for row in rows
        ]


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    resync()
