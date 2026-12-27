"""What scripts/test-restore.ps1 does inside the test platform. One step per call: load, contents or go_on."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from src.dags.helpers.order import HR, PLANS, PUBLISHING, RANKING
from src.sources.hr import load_history
from src.sources.hr.capture import resync
from src.utils import object_store, settings
from src.utils.postgres import query
from tests.integration.conftest import Platform

platform = Platform()


def rename(person: str, name: str) -> None:
    platform.hr("UPDATE app.employee SET last_name = %s, updated_at = now() WHERE id = %s", (name, person))


def contents() -> dict[str, list]:
    """Everything a backup has to bring back: per table how many rows and a checksum of them, the rights, and every file."""
    found: dict[str, list] = {}
    for layer in ("bronze", "silver", "gold"):
        for table in platform.lake(f"SHOW TABLES IN lakehouse.{layer}"):
            name = f"lakehouse.{layer}.`{table.tableName}`"
            [row] = platform.lake(f"SELECT count(*) AS n, bit_xor(xxhash64(*)) AS checksum FROM {name}")
            [times] = platform.lake(
                f"SELECT count(*) AS n FROM lakehouse.{layer}.`{table.tableName}`.snapshots"
            )
            found[name] = [row.n, row.checksum, times.n]
    for database in (settings.source_db("hr_admin"), settings.ops_db()):
        tables = query(
            database,
            """SELECT format('%I.%I', n.nspname, c.relname), coalesce(c.relacl::text, '') FROM pg_class c
               JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE c.relkind = 'r' AND n.nspname IN ('app', 'serving', 'ops')""",
        )
        for name, rights in tables:
            rows = query(
                database, f"SELECT count(*), md5(string_agg(t::text, '|' ORDER BY t::text)) FROM {name} t"
            )
            found[name] = [*rows[0], rights]
    for bucket in ("landing", "lakehouse"):
        for file in object_store.list_files("", bucket):
            found[f"{bucket}/{file.key}"] = [file.size, file.etag]
    return found


def load() -> None:
    load_history.prepare(Path("data/test/excel"))
    for stages in (PLANS, HR, RANKING + PUBLISHING):
        platform.run(stages)
    # One change that is in the history, and one that is still waiting in a file
    rename(platform.employee(0), "In the history")
    platform.capture(1)
    platform.history()
    rename(platform.employee(1), "Waiting in a file")
    platform.capture(1)


def show() -> None:
    """One line for each. The script compares them, because nothing in here survives that the platform is deleted."""
    for name, value in sorted(contents().items()):
        print("=", name, json.dumps(value))


def go_on() -> None:
    """The steps after a restore, and one more change in the HR application."""

    def versions() -> int:
        [row] = platform.lake("SELECT count(*) AS n FROM lakehouse.silver.employee")
        return row.n

    before = versions()
    resync.resync()
    platform.history()
    assert versions() == before + 1, (
        "only the change that was waiting is new: a full copy alone makes no history"
    )
    platform.compare()

    person = platform.employee(2)
    rename(person, "After the restore")
    assert platform.capture(1) == 1
    platform.history()
    assert platform.versions("employee", person)[-1].last_name == "After the restore"
    assert versions() == before + 2
    platform.compare()
    assert platform.plans() == 0, "the vendor's files are known, so nothing is loaded again"
    platform.recommendations()
    print("The platform goes on: full copy, waiting change, new change, plans and recommendations")


if __name__ == "__main__":
    if os.environ.get("TEST_PLATFORM") != "yes":
        sys.exit("This changes data. Start it with: run.cmd test restore")
    {"load": load, "contents": show, "go_on": go_on}[sys.argv[1]]()
