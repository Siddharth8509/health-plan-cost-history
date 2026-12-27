"""Change capture: reads the HR database's write-ahead log and stores every change as a file.

On AWS, DMS could do this work, with an adapter (docs/aws-and-vm.md). Three rules make it safe:

1. Postgres is told that changes are handled only AFTER their file is stored. A crash can repeat a change
   but never lose one. Repeats have the same change number, so the silver layer drops them.
2. In quiet periods it still confirms how far it has read, so Postgres can throw away old log files.
3. It never creates its own starting point. The history loader or a resync does, because only they know
   which copy of the tables the changes have to follow. For the same reason it refuses to read on when the
   database is suddenly another server, or was put back to an earlier moment.
"""

from __future__ import annotations

import json
import logging
import select
import signal
import time
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import psycopg2
import psycopg2.extras

from src.sources.hr.capture.files import Change, change_key, parse_time, place, store
from src.sources.hr.capture.server import confirmed_before, generation_to_go_on, lsn_to_int, server_of
from src.sources.hr.tables import PRIMARY_KEYS, SCHEMA, TABLES
from src.utils import settings
from src.utils.postgres import connection, query
from src.utils.run_log import get_state, record_rejected

log = logging.getLogger("capture")
SLOT = "lakehouse_capture"
OPS = ("I", "U", "D")
# A resync notes in the platform's state that it has begun. Its starting point only counts once it is finished.
RESYNC, UNFINISHED = "resync", "unfinished"


class ChangeBuffer:
    """Collects changes in memory until they are written, and knows what is safe to confirm."""

    def __init__(self) -> None:
        self.changes: dict[str, list[Change]] = defaultdict(list)
        self.types: dict[str, dict[str, str]] = {}
        self.size = 0
        self.first_at: float | None = None
        self.in_transaction = False
        self.commit_end = 0  # end of the last transaction received completely
        self.generation = 0  # how often a full copy started again, see server.py
        self._position = 0
        self._counter = 0
        self._committed_at: datetime | None = None

    def add(self, payload: str, data_start: int) -> None:
        event = json.loads(payload, parse_float=Decimal)
        action = event["action"]
        if action == "B":
            self.in_transaction = True
            self._position = place(self.generation, lsn_to_int(event["lsn"]))
            self._committed_at = parse_time(event["timestamp"])
            self._counter = 0
        elif action == "C":
            self.in_transaction = False
            self.commit_end = data_start
        elif action == "T":
            # A truncate has no rows to describe. Only a new full copy can repair history after one.
            log.error("TRUNCATE on %s is not captured. Run: run.cmd resync", event["table"])
            record_rejected("hr_history", event["table"], "TRUNCATE is not captured, run a resync", 1)
        elif action in OPS and event["table"] in TABLES:
            self._add_row(action, event)

    def _add_row(self, action: str, event: dict[str, Any]) -> None:
        table = event["table"]
        before = event.get("identity", [])
        columns = before if action == "D" else event["columns"]
        old = {c["name"]: c["value"] for c in before}
        # Postgres leaves out large values that an update didn't touch. The old row still has them.
        new = old | {c["name"]: c["value"] for c in columns}
        # The newest type counts: the application can change it while capture is running.
        self.types.setdefault(table, {}).update((c["name"], c["type"]) for c in [*before, *columns])
        if action == "U" and any(old.get(k, new.get(k)) != new.get(k) for k in PRIMARY_KEYS[table]):
            # Another key is another record. Only an update would leave the old one in gold for ever.
            self._append(table, "D", old)
            self._append(table, "I", new)
        else:
            self._append(table, action, new)

    def _append(self, table: str, action: str, values: Mapping[str, Any]) -> None:
        self._counter += 1
        assert self._committed_at is not None
        self.changes[table].append(Change(action, self._committed_at, self._position, self._counter, values))
        self.size += 1
        if self.first_at is None:
            self.first_at = time.monotonic()

    def take(self) -> dict[str, list[Change]]:
        taken, self.changes = dict(self.changes), defaultdict(list)
        self.size, self.first_at = 0, None
        return taken


def tables_without_old_rows() -> list[str]:
    """The tables we follow for which Postgres doesn't log the complete old row (REPLICA IDENTITY FULL)."""
    rows = query(
        settings.source_db("capture"),
        """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s AND c.relname = ANY(%s) AND c.relreplident <> 'f' ORDER BY c.relname""",
        (SCHEMA, list(TABLES)),
    )
    return [r[0] for r in rows]


class Capture:
    def __init__(self, slot: str = SLOT, flush_seconds: float = 10, flush_events: int = 10_000) -> None:
        self.slot = slot
        self.flush_seconds = flush_seconds
        self.flush_events = flush_events
        self.heartbeat_seconds = 15.0
        self.buffer = ChangeBuffer()
        self.stopping = False
        self.confirmed = 0
        self.events_total = 0
        self.last_event_at: datetime | None = None
        self.started_at = datetime.now(timezone.utc)
        self._heartbeat_due = 0.0
        self._pii_key = settings.pii_hash_key()

    def stop(self, *_: object) -> None:
        self.stopping = True

    def run(self, until: Callable[[], bool] = lambda: False) -> None:
        if not self._wait_for_slot():
            return
        self._check_old_rows()
        conn = psycopg2.connect(
            **settings.source_db("capture").connect_args(),
            connection_factory=psycopg2.extras.LogicalReplicationConnection,
        )
        try:
            self.confirmed = confirmed_before(self.slot)
            self.buffer.generation = generation_to_go_on(server_of(conn), self.confirmed)
            cursor = conn.cursor()
            cursor.start_replication(
                slot_name=self.slot,
                decode=True,
                status_interval=10,
                options={
                    "format-version": "2",
                    "include-lsn": "true",
                    "include-timestamp": "true",
                    "include-transaction": "true",
                    "add-tables": f"{SCHEMA}.*",
                },
            )
            log.info("Reading changes from slot %s", self.slot)
            while not self.stopping and not until():
                message = cursor.read_message()
                if message is not None:
                    self.buffer.add(message.payload, message.data_start)
                if self._flush_is_due():
                    self._flush(cursor)
                self._heartbeat()
                if message is None:
                    self._confirm_when_idle(cursor)
                    select.select([cursor], [], [], 1.0)
            self._flush(cursor)
        finally:
            conn.close()
            log.info("Stopped")

    # ------------------------------------------------------------------ steps
    def _wait_for_slot(self) -> bool:
        """Before the first load, waiting is normal. After it, changes are being missed: then capture doesn't
        say that it is alive, so that the alert goes off."""
        told = False
        while not self.stopping:
            found = query(
                settings.source_db("capture"),
                "SELECT wal_status FROM pg_replication_slots WHERE slot_name = %s",
                (self.slot,),
            )
            if found and found[0][0] == "lost":
                raise RuntimeError("Postgres deleted changes we had not read yet. Run: run.cmd resync")
            if found and get_state(RESYNC) != UNFINISHED:
                return True
            if get_state("source_loaded") is None:
                self._heartbeat()
                if not told:
                    log.info("Waiting for a starting point. Run: run.cmd load-history")
            elif not told:
                log.error("There is no starting point, so changes are being missed. Run: run.cmd resync")
            told = True
            time.sleep(5)
        return False

    def _check_old_rows(self) -> None:
        """Without the whole old row in the log, a delete arrives empty and large values disappear."""
        for table in tables_without_old_rows():
            log.error("%s doesn't log its old rows. Run: run.cmd resync", table)
            record_rejected("hr_history", table, "The log has no complete old rows, run a resync", 1)

    def _flush_is_due(self) -> bool:
        b = self.buffer
        if b.size >= self.flush_events:
            return True
        old = b.first_at is not None and time.monotonic() - b.first_at >= self.flush_seconds
        return old and not b.in_transaction

    def _flush(self, cursor: Any) -> None:
        now = datetime.now(timezone.utc)
        for table, changes in self.buffer.take().items():
            key = change_key(table, now)
            store(key, table, [changes], self.buffer.types[table], self._pii_key)
            self._record(table, key, changes)
            self.events_total += len(changes)
            self.last_event_at = changes[-1].committed_at
        self._confirm(cursor, self.buffer.commit_end)

    def _confirm_when_idle(self, cursor: Any) -> None:
        """Nothing is waiting, so everything Postgres has sent, ours or not, is handled."""
        if self.buffer.size == 0 and not self.buffer.in_transaction:
            self._confirm(cursor, max(self.buffer.commit_end, cursor.wal_end))

    def _confirm(self, cursor: Any, position: int) -> None:
        if position > self.confirmed:
            cursor.send_feedback(write_lsn=position, flush_lsn=position, force=True)
            self.confirmed = position

    # ------------------------------------------------------------------ bookkeeping
    def _record(self, table: str, key: str, changes: list[Change]) -> None:
        count = {op: sum(c.op == op for c in changes) for op in OPS}
        with connection(settings.ops_db()) as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO ops.capture_batch
                     (table_name, path, inserts, updates, deletes, first_commit, last_commit)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (
                    table,
                    key,
                    count["I"],
                    count["U"],
                    count["D"],
                    changes[0].committed_at,
                    changes[-1].committed_at,
                ),
            )
        log.info("%s: %d changes -> %s", table, len(changes), key)

    def _heartbeat(self) -> None:
        if time.monotonic() < self._heartbeat_due:
            return
        self._heartbeat_due = time.monotonic() + self.heartbeat_seconds
        with connection(settings.source_db("capture")) as conn, conn.cursor() as cur:
            cur.execute(
                """SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), confirmed_flush_lsn)::bigint
                   FROM pg_replication_slots WHERE slot_name = %s""",
                (self.slot,),
            )
            found = cur.fetchone()
        with connection(settings.ops_db()) as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO ops.capture_status
                     (slot_name, heartbeat_at, started_at, confirmed_lsn, backlog_bytes, last_event_at, events_total)
                   VALUES (%s, now(), %s, %s, %s, %s, %s)
                   ON CONFLICT (slot_name) DO UPDATE SET
                     heartbeat_at = now(), started_at = EXCLUDED.started_at, confirmed_lsn = EXCLUDED.confirmed_lsn,
                     backlog_bytes = EXCLUDED.backlog_bytes, events_total = EXCLUDED.events_total,
                     last_event_at = COALESCE(EXCLUDED.last_event_at, ops.capture_status.last_event_at)""",
                (self.slot, self.started_at, self.confirmed, found[0] if found else 0, self.last_event_at,
                 self.events_total),
            )  # fmt: skip


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    capture = Capture()
    signal.signal(signal.SIGTERM, capture.stop)
    signal.signal(signal.SIGINT, capture.stop)
    capture.run()


if __name__ == "__main__":
    main()
