"""The run log: what each job did, how far it read, and what its checks found.

Grafana reads these tables directly, so a job that forgets to log is a job nobody can see.
"""

from __future__ import annotations

import json
import logging
import os
import traceback
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from src.utils import settings
from src.utils.postgres import connection, execute, query

log = logging.getLogger(__name__)


@dataclass
class Counts:
    """Filled in by the job while it runs."""

    read: int = 0
    inserted: int = 0
    updated: int = 0
    deleted: int = 0
    rejected: int = 0
    skipped: bool = False
    message: str | None = None

    @property
    def changed(self) -> int:
        return self.inserted + self.updated + self.deleted


def code_version() -> str:
    """Which code is at work. It is built into every image, so that a number leads back to the code that made it."""
    return os.environ.get("CODE_VERSION") or "unknown"


@contextmanager
def job_run(pipeline: str, layer: str, table: str, job: str) -> Generator[Counts]:
    """Record one step for one table. An error is logged as failed and raised again."""
    db = settings.ops_db()
    run_id = query(
        db,
        """INSERT INTO ops.job_run (pipeline, layer, table_name, job_name, airflow_run_id, code_version, status)
           VALUES (%s, %s, %s, %s, %s, %s, 'running') RETURNING id""",
        (pipeline, layer, table, job, settings.airflow_run_id(), code_version()),
    )[0][0]
    counts = Counts()
    try:
        yield counts
    except BaseException as error:
        text = "".join(traceback.format_exception_only(type(error), error)).strip()
        # Java adds its whole call stack. The first lines say what went wrong.
        text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(("at ", "... ")))
        _finish(run_id, "failed", counts, text[:2000])
        raise
    status = "skipped" if counts.skipped else "success"
    _finish(run_id, status, counts, counts.message)
    log.info(
        "%s.%s %s: read %d, inserted %d, updated %d, deleted %d, rejected %d",
        layer, table, status, counts.read, counts.inserted, counts.updated, counts.deleted, counts.rejected,
    )  # fmt: skip


def _finish(run_id: int, status: str, c: Counts, message: str | None) -> None:
    execute(
        settings.ops_db(),
        """UPDATE ops.job_run SET status = %s, finished_at = clock_timestamp(), rows_read = %s, rows_inserted = %s,
                  rows_updated = %s, rows_deleted = %s, rows_rejected = %s, message = %s
           WHERE id = %s""",
        (status, c.read, c.inserted, c.updated, c.deleted, c.rejected, message, run_id),
    )


def close_abandoned(airflow_run_id: str | None = None) -> None:
    """A job that was killed can't report. Without this its rows would say "running" forever.

    Closes the rows of one Airflow run, or of all of them. What a person started by hand has no run and is left alone.
    """
    execute(
        settings.ops_db(),
        """UPDATE ops.job_run SET status = 'failed', finished_at = now(), message = 'Stopped without a report'
           WHERE status = 'running' AND airflow_run_id = coalesce(%s, airflow_run_id)""",
        (airflow_run_id,),
    )


def get_watermark(pipeline: str, layer: str, table: str) -> int:
    rows = query(
        settings.ops_db(),
        "SELECT value FROM ops.watermark WHERE pipeline = %s AND layer = %s AND table_name = %s",
        (pipeline, layer, table),
    )
    return rows[0][0] if rows else 0


def set_watermark(pipeline: str, layer: str, table: str, value: int) -> None:
    execute(
        settings.ops_db(),
        """INSERT INTO ops.watermark (pipeline, layer, table_name, value) VALUES (%s, %s, %s, %s)
           ON CONFLICT (pipeline, layer, table_name) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
        (pipeline, layer, table, value),
    )


def unannounced(pipeline: str) -> dict[str, int]:
    """The gold tables with news that nobody has been told about yet, and how far each of them is now."""
    rows = query(
        settings.ops_db(),
        """SELECT gold.table_name, gold.value FROM ops.watermark gold
           LEFT JOIN ops.watermark told ON told.pipeline = gold.pipeline AND told.layer = 'announced'
                                       AND told.table_name = gold.table_name
           WHERE gold.pipeline = %s AND gold.layer = 'gold' AND gold.value > COALESCE(told.value, 0)""",
        (pipeline,),
    )
    return dict(rows)


def note_announced(pipeline: str, tables: Mapping[str, int]) -> None:
    for table, value in tables.items():
        set_watermark(pipeline, "announced", table, value)


def loaded_paths(pipeline: str) -> set[str]:
    return {
        r[0]
        for r in query(settings.ops_db(), "SELECT path FROM ops.loaded_file WHERE pipeline = %s", (pipeline,))
    }


def record_loaded_files(rows: list[tuple[str, str, str, str, int, int]]) -> None:
    """Rows are (path, pipeline, table, etag, size, batch id)."""
    from psycopg2.extras import execute_values

    if not rows:
        return
    with connection(settings.ops_db()) as conn, conn.cursor() as cur:
        execute_values(
            cur,
            """INSERT INTO ops.loaded_file (path, pipeline, table_name, etag, size_bytes, batch_id) VALUES %s
               ON CONFLICT (path) DO NOTHING""",
            rows,
        )


def record_rejected(
    pipeline: str, table: str, reason: str, row_count: int, example: str | None = None
) -> None:
    if row_count:
        execute(
            settings.ops_db(),
            """INSERT INTO ops.rejected_rows (pipeline, table_name, reason, row_count, example)
               VALUES (%s, %s, %s, %s, %s)""",
            (pipeline, table, reason, row_count, example),
        )


def record_check(
    check: str, table: str, checked: int, failed: int, skipped: int = 0, details: dict[str, Any] | None = None
) -> None:
    execute(
        settings.ops_db(),
        """INSERT INTO ops.data_check (check_name, table_name, passed, checked_count, failed_count, skipped_count, details)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (
            check,
            table,
            failed == 0,
            checked,
            failed,
            skipped,
            json.dumps(details, default=str) if details else None,
        ),
    )


def set_state(name: str, value: str) -> None:
    execute(
        settings.ops_db(),
        """INSERT INTO ops.platform_state (name, value) VALUES (%s, %s)
           ON CONFLICT (name) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
        (name, value),
    )


def get_state(name: str) -> str | None:
    rows = query(settings.ops_db(), "SELECT value FROM ops.platform_state WHERE name = %s", (name,))
    return rows[0][0] if rows else None


def next_batch_id(pipeline: str) -> int:
    """A number that only goes up. A clock would not do: a laptop's can jump back after sleep."""
    with connection(settings.ops_db()) as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO ops.watermark (pipeline, layer, table_name, value) VALUES (%s, 'bronze', '(batch number)', 1)
               ON CONFLICT (pipeline, layer, table_name) DO UPDATE SET value = ops.watermark.value + 1, updated_at = now()
               RETURNING value""",
            (pipeline,),
        )
        return cur.fetchone()[0]
