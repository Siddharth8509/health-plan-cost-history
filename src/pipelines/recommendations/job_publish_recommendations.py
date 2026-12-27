"""gold.plan_recommendations -> Postgres (schema `serving`), where the HR application reads them.

Only the rows that differ are written, in one transaction. So the application sees the old lists or the new ones, never
half of them, and a night without changes writes nothing. The job refuses to publish when a plan year is missing or much
smaller than what is online now, until somebody accepts that with their name (losses.py).
"""

from __future__ import annotations

import argparse
import csv
import io
import logging
from collections.abc import Iterable, Mapping

from pyspark.sql import SparkSession

from src.pipelines.recommendations.losses import (
    FEW_PEOPLE,
    HOW_TO_ACCEPT,
    accepted_shares,
    is_too_much,
    use_acceptances,
)
from src.pipelines.recommendations.ranking import KEEP
from src.sources.plan_feed.current import gold_behind
from src.utils import settings
from src.utils import spark as spark_utils
from src.utils.merge import Changes
from src.utils.postgres import connection
from src.utils.refusal import RefusedError, start
from src.utils.run_log import get_watermark, job_run, set_watermark

log = logging.getLogger(__name__)
PIPELINE = "recommendations"
TABLE = "plan_recommendations"
KEYS = ("onboarding_period_id", "rank")
COLUMNS = (
    *KEYS,
    "plan_id", "plan_year", "monthly_premium_after_allowance", "expected_yearly_cost",
    "bad_year_cost", "coverage_score", "total_score", "label", "calculated_at", "is_frozen",
)  # fmt: skip


def refusals(
    online: dict[int, int], new: dict[int, int], accepted: Mapping[int, float] | None = None
) -> list[str]:
    """Reasons not to publish. Compares the number of rows per plan year. `accepted` has the years for which somebody
    said yes to a loss, and which share of the rows has to be left."""
    problems, accepted = [], accepted or {}
    if not new:
        problems.append("there is nothing to publish")
    for year, rows in sorted(online.items()):
        now = new.get(year, 0)
        if not is_too_much(rows, now, few=FEW_PEOPLE * KEEP) or now >= rows * accepted.get(year, 1):
            continue
        if year not in new:
            problems.append(f"plan year {year} is missing ({rows} rows are online)")
        else:
            problems.append(f"plan year {year} would shrink from {rows} to {new[year]} rows")
    return problems


def as_csv(rows: Iterable[Iterable]) -> io.StringIO:
    text = io.StringIO()
    csv.writer(text, lineterminator="\n").writerows(rows)
    text.seek(0)
    return text


def values(table: str, columns: Iterable[str]) -> str:
    return "(" + ", ".join(f"{table}.{c}" for c in columns) + ")"


def publish(lists: io.StringIO) -> Changes:
    """Makes the application's table equal to these lists, and says how many rows that took."""
    online, columns = f"serving.{TABLE}", ", ".join(COLUMNS)
    others = [c for c in COLUMNS if c not in KEYS]
    same_row = f"{values('new', KEYS)} = {values('online', KEYS)}"
    with connection(settings.source_db("publisher")) as conn, conn.cursor() as cur:
        # The application reads on. Only a second publication has to wait, because it compares with what this one writes.
        cur.execute(f"LOCK TABLE {online} IN SHARE ROW EXCLUSIVE MODE")
        # A temporary table is gone after the commit, and also after a crash. It needs no right to make tables here.
        cur.execute(f"CREATE TEMP TABLE new_lists (LIKE {online} INCLUDING INDEXES) ON COMMIT DROP")
        cur.copy_expert(f"COPY new_lists ({columns}) FROM STDIN WITH (FORMAT csv)", lists)

        def rows_per_year(table: str) -> dict[int, int]:
            cur.execute(f"SELECT plan_year, count(*) FROM {table} GROUP BY 1")
            return dict(cur.fetchall())

        before = rows_per_year(online)
        new = rows_per_year("new_lists")
        if problems := refusals(before, new, accepted_shares(before)):
            raise RefusedError(f"Not published: {'; '.join(problems)}. {HOW_TO_ACCEPT}")

        def changed(statement: str) -> int:
            cur.execute(statement)
            return cur.rowcount

        changes = Changes(
            deleted=changed(
                f"DELETE FROM {online} online WHERE NOT EXISTS (SELECT 1 FROM new_lists new WHERE {same_row})"
            ),
            updated=changed(
                f"""UPDATE {online} online SET ({", ".join(others)}) = {values("new", others)} FROM new_lists new
                    WHERE {same_row} AND {values("online", others)} IS DISTINCT FROM {values("new", others)}"""
            ),
            # Not with NOT EXISTS, as above. If Postgres knows that the table is empty, as in the first load, it reads the
            # whole table again for every row, while it grows. That took a minute for 86,000 rows, and this one second.
            inserted=changed(
                f"INSERT INTO {online} ({columns}) SELECT {columns} FROM new_lists ON CONFLICT DO NOTHING"
            ),
        )
    use_acceptances()
    return changes


def run(spark: SparkSession) -> int:
    with job_run(PIPELINE, "serving", TABLE, "job_publish_recommendations") as counts:
        snapshot = spark_utils.current_snapshot(spark, f"gold.{TABLE}")
        if snapshot is None or snapshot == get_watermark(PIPELINE, "serving", TABLE):
            counts.skipped = True
            # The ranking has looked and lost nothing: what somebody accepted has been repaired. If it didn't look, because
            # it waits for a delivery, their yes still counts.
            if not gold_behind():
                use_acceptances()
            return 0
        lists = spark.table(f"lakehouse.gold.{TABLE}").select(*COLUMNS)
        counts.read = lists.count()
        changes = publish(as_csv(lists.toLocalIterator()))
        counts.inserted, counts.updated, counts.deleted = changes.inserted, changes.updated, changes.deleted
        # After a crash before this line the next run compares once more, and finds nothing to write.
        set_watermark(PIPELINE, "serving", TABLE, snapshot)
        return counts.changed


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    spark = spark_utils.session("publish_recommendations")
    published = run(spark)
    spark.stop()
    spark_utils.report(published)


if __name__ == "__main__":
    start(main)
