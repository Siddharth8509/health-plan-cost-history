"""Small helpers around psycopg2, so connections are always closed and transactions always end."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import psycopg2
import psycopg2.extensions

from src.utils.settings import Database


@contextmanager
def connection(database: Database, autocommit: bool = False) -> Generator[psycopg2.extensions.connection]:
    """Commit when the block succeeds, roll back when it fails, close in both cases."""
    conn = psycopg2.connect(**database.connect_args())
    conn.autocommit = autocommit
    try:
        yield conn
        if not autocommit:
            conn.commit()
    except BaseException:
        if not autocommit:
            conn.rollback()
        raise
    finally:
        conn.close()


def query(database: Database, sql: str, params: Any = None) -> list[tuple]:
    with connection(database) as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def execute(database: Database, sql: str, params: Any = None) -> None:
    with connection(database) as conn, conn.cursor() as cur:
        cur.execute(sql, params)
