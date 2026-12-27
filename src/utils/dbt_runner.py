"""Runs one dbt command, saves what every model and test did, and publishes the reports if all tests passed.

python -m src.utils.dbt_runner build
python -m src.utils.dbt_runner freshness
python -m src.utils.dbt_runner build --select mrt_affordability_report+
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

from src.utils import settings
from src.utils.postgres import connection
from src.utils.run_log import code_version, job_run

log = logging.getLogger(__name__)
SHORT = {"freshness": ["source", "freshness"]}
FAILED = {"error", "fail", "runtime error"}
FIGURES = "mrt_business_figures"


def read_results(target: Path) -> tuple[str, list[dict[str, Any]]]:
    """The file dbt writes at the end of every command. Freshness has its own file, with other names in it."""
    found = [f for f in (target / "run_results.json", target / "sources.json") if f.exists()]
    if not found:
        return "", []
    content = json.loads(max(found, key=lambda f: f.stat().st_mtime).read_text())
    return content["metadata"]["invocation_id"], content["results"]


def to_rows(invocation: str, results: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    rows = []
    for r in results:
        node = r["unique_id"]
        kind, _, rest = node.partition(".")
        # test.project.name.hash, and source.project.source_name.table
        parts = rest.split(".")
        name = ".".join(parts[1:]) if kind == "source" else parts[-1] if kind == "unit_test" else parts[1]
        message = r.get("message") or r.get("error")
        rows.append(
            (
                invocation, node, "freshness" if kind == "source" else kind, name, r["status"],
                r.get("execution_time") or 0.0, r.get("failures"), str(message)[:2000] if message else None,
            )
        )  # fmt: skip
    return rows


def save(rows: list[tuple[Any, ...]]) -> None:
    from psycopg2.extras import execute_values

    if rows:
        with connection(settings.ops_db()) as conn, conn.cursor() as cur:
            execute_values(
                cur,
                """INSERT INTO ops.dbt_result
                     (invocation_id, node_id, resource_type, name, status, execution_s, failures, message, code_version)
                   VALUES %s""",
                [(*row, code_version()) for row in rows],
            )


def built_reports(rows: list[tuple[Any, ...]]) -> list[str]:
    """The reports (mrt_...) this run has built."""
    return [row[3] for row in rows if row[2] == "model" and row[3].startswith("mrt_") and row[4] == "success"]


def publish(reports: list[str]) -> None:
    """Copies the tested reports to where people read them. Each table is swapped in one step.

    dbt replaces a table first and tests it afterwards. So it works in a schema of its own, and a report with a mistake
    never gets here.
    """
    import trino

    lakehouse = trino.dbapi.connect(**settings.trino_connect_args(), catalog="lakehouse")
    with job_run("reports", "dbt", "reports", "dbt") as counts, lakehouse as lake:
        cursor = lake.cursor()
        cursor.execute("CREATE SCHEMA IF NOT EXISTS reports")
        cursor.fetchall()
        for report in reports:
            cursor.execute(
                f"CREATE OR REPLACE TABLE reports.{report} "
                "COMMENT 'Built and tested by dbt. What the columns mean: docs/data-dictionary.md' "
                f"AS SELECT * FROM reports_build.{report}"
            )
            counts.inserted += cursor.fetchall()[0][0]
        if FIGURES in reports:
            cursor.execute(
                f"SELECT topic, plan_year, day, company, item, sort_order, value FROM reports.{FIGURES}"
            )
            save_figures(cursor.fetchall())


def save_figures(figures: list[Any]) -> None:
    """Copies the totals to the run log's database. Grafana then shows them in milliseconds, without asking Trino."""
    from psycopg2.extras import execute_values

    if not figures:
        raise RuntimeError(f"{FIGURES} is empty, so the dashboards keep the figures they have")
    # One transaction: a dashboard sees the old figures or the new ones, never half of them.
    with connection(settings.ops_db()) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM ops.business_figure")
        execute_values(
            cur,
            """INSERT INTO ops.business_figure (topic, plan_year, day, company, item, sort_order, value)
               VALUES %s""",
            figures,
            page_size=5000,
        )


def main(arguments: list[str]) -> int:
    from dbt.cli.main import dbtRunner

    command = arguments[0] if arguments else "build"
    target = Path("target")
    for old in ("run_results.json", "sources.json"):
        (target / old).unlink(missing_ok=True)

    with job_run("reports", "dbt", command, "dbt") as counts:
        outcome = dbtRunner().invoke([*SHORT.get(command, [command]), *arguments[1:]])
        rows = to_rows(*read_results(target))
        save(rows)
        failed = [row for row in rows if row[4] in FAILED]
        counts.read = len(rows)
        counts.inserted = sum(
            1 for row in rows if row[4] == "success" and row[2] in ("model", "snapshot", "seed")
        )
        if not outcome.success:
            names = ", ".join(row[3] for row in failed) or outcome.exception or "see the log above"
            raise RuntimeError(f"dbt {command} failed: {names}")
    # Only "build" tests what it builds. "run" doesn't, so its result stays where dbt put it.
    if command == "build" and (reports := built_reports(rows)):
        publish(reports)
    print(json.dumps({"changed": counts.inserted}), flush=True)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        sys.exit(main(sys.argv[1:]))
    except RuntimeError as error:
        log.error("%s", error)
        sys.exit(1)
