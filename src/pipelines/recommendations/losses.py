"""Losing many lists at once is a mistake in the data, much more often than a decision. So the jobs stop.

That goes for the job that makes the lists and for the one that publishes them, for every plan year by itself. Somebody who
knows that it is right says so with their name. It counts for both jobs, until the lists are published, and only for a loss
of that size:

    python -m src.pipelines.recommendations.losses --plan-year 2028 --accept-loss-by "Robin Smith"

This runs in the small image without Spark.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable

from src.sources.plan_feed.delivery import accept_loss, accepted_loss, use_acceptance
from src.utils import settings
from src.utils.postgres import query

PIPELINE = "recommendations"
SMALLEST_SHARE = 0.7  # a plan year may lose at most 30% between two runs
FEW_PEOPLE = 10  # with fewer people a share says nothing: one of three is already a third
LEEWAY = 0.05  # HR data goes on changing between the yes and the next run
# Kept like the yes to a vendor's delivery. That one has a day and a state where we have these words.
LISTS = ("recommended lists", "all states")
HOW_TO_ACCEPT = (
    "If this is right: docker compose --profile jobs run --rm --no-deps tools-job "
    'src.pipelines.recommendations.losses --plan-year <year> --accept-loss-by "<name>"'
)


def is_too_much(before: int, now: int, few: int = FEW_PEOPLE) -> bool:
    return before >= few and now < before * SMALLEST_SHARE


def share_left(message: str, year: int) -> float:
    """How much of a plan year was still there, from the message of the job that stopped. Nothing, if the year was missing."""
    about = re.search(rf"plan year {year}\b[^;]*", message)
    if about and (gone := re.search(r"(\d+) of (\d+) enrollments", about[0])):
        return 1 - int(gone[1]) / int(gone[2])
    if about and (rows := re.search(r"from (\d+) to (\d+) rows", about[0])):
        return int(rows[2]) / int(rows[1])
    return 0


def accepted_shares(years: Iterable[int]) -> dict[int, float]:
    """The years that somebody has accepted a loss for, and how much of each has to be left at least."""
    accepted = {year: accepted_loss(*LISTS, year) for year in years}
    return {
        year: max(0, min(share_left(message, year) for message in yes["losses"]) - LEEWAY)
        for year, yes in accepted.items()
        if yes
    }


def use_acceptances() -> None:
    """Nothing waits to be published any more, so a later loss needs a new yes."""
    waiting = query(
        settings.ops_db(),
        "SELECT name FROM ops.platform_state WHERE starts_with(name, %s)",
        (f"accepted_loss {' '.join(LISTS)} ",),
    )
    for (name,) in waiting:
        use_acceptance(*LISTS, int(name.split()[-1]))


def what_stopped(year: int) -> list[str]:
    """Why the ranking or the publishing stopped the last time, if that was because of this plan year."""
    rows = query(
        settings.ops_db(),
        """SELECT message FROM (
             SELECT DISTINCT ON (layer) status, message FROM ops.job_run
             WHERE pipeline = %s AND layer IN ('gold', 'serving') AND status <> 'running' ORDER BY layer, id DESC) newest
           WHERE status = 'failed' AND message ~ %s""",
        (PIPELINE, rf"plan year {year}\y"),
    )
    return [message.removesuffix(HOW_TO_ACCEPT).strip() for (message,) in rows]


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--plan-year", type=int, required=True)
    parser.add_argument(
        "--accept-loss-by", metavar="NAME", required=True, help="who says that the loss is right"
    )
    args = parser.parse_args()
    if not (name := args.accept_loss_by.strip()):
        parser.error("--accept-loss-by needs the name of a person")
    if not (stopped := what_stopped(args.plan_year)):
        sys.exit(f"No job has stopped because of plan year {args.plan_year}, so there is nothing to accept")
    accept_loss(*LISTS, args.plan_year, name, stopped)
    print(f"{name} accepts for plan year {args.plan_year}:", *stopped, sep="\n  ")
    print(r"Now rank and publish again: .\run.cmd run dag_recommendations")


if __name__ == "__main__":
    main()
