"""Makes the next run of dag_plan_feed build all plan, price and cost tables again from bronze.

    python -m src.sources.plan_feed.rebuild

For after a repair in our own code, or when somebody changed a table by hand. The jobs only read what is newer than
their bookmark, so running them again would change nothing. This sets the bookmarks back to the start.

The rebuild itself is a normal run: silver, the check on the number of plans, then gold. The check forgets too, so gold
waits until the tables as they were built again have passed it. If they don't, people keep the last good plans and
prices, and silver is built once more in the next run. Only `bronze` stays: it gives every delivery its number.

This runs in the small image without Spark.
"""

from __future__ import annotations

import argparse

from src.sources.plan_feed.schema import PIPELINE
from src.utils import settings
from src.utils.postgres import execute, query

# "announced" as well: otherwise the recommendations wouldn't hear about a price that was repaired
LAYERS = ["silver", "check", "gold", "announced"]
LONGEST_JOB = "6 hours"  # an older one was killed, and never wrote down its end


def stop_while_running() -> None:
    """A job that is running would write its old bookmark after us."""
    running = query(
        settings.ops_db(),
        """SELECT DISTINCT job_name FROM ops.job_run
           WHERE pipeline = %s AND status = 'running' AND started_at > now() - %s::interval ORDER BY job_name""",
        (PIPELINE, LONGEST_JOB),
    )
    if running:
        raise SystemExit(f"Still running: {', '.join(name for (name,) in running)}. Wait until it is done.")


def forget() -> None:
    stop_while_running()
    execute(
        settings.ops_db(),
        "UPDATE ops.watermark SET value = 0, updated_at = now() WHERE pipeline = %s AND layer = ANY(%s)",
        (PIPELINE, LAYERS),
    )


def main() -> None:
    argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    ).parse_args()
    forget()
    print(r"Done. Now build the tables: .\run.cmd run dag_plan_feed")


if __name__ == "__main__":
    main()
