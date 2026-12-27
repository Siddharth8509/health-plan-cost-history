"""Looks at a vendor delivery before it is loaded, and compares it with the one before.

    python -m tools.check_delivery data/incoming/2027-03-01            only look
    python -m tools.check_delivery data/incoming/2027-03-01 --upload   look, and store the files if nothing blocks
    python -m tools.check_delivery --stored 2026-10-15                 look at files that are already in the landing zone

The folder must be named after the delivery date and hold <year>/<state>/<file>.csv, as the vendor sends them. The
rules are in src/sources/plan_feed/delivery.py, and the load uses the same ones. What the answer means:

    blocks    loading this would do damage. The vendor has to send something else
    loss      far less than last time. The load refuses it, until a person says that it is right
    look at   can be loaded, but somebody should have an opinion on it

A person who is sure that a loss is right adds their name. It counts once, for this delivery:

    python -m tools.check_delivery --stored 2026-10-15 --accept-loss-by "Robin Smith"

A delivery that was refused would be refused again every night. This moves it out of the way, to refused/... :

    python -m tools.check_delivery --set-aside 2026-10-15

A file in the wrong place stops the load too. This moves that one file, or all such files in a folder:

    python -m tools.check_delivery --set-aside "plan_feed/2026-10-15/2027/AZ/notes.txt"
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from posixpath import commonpath

from src.sources.plan_feed.delivery import (
    LANDING,
    TAKE_BACK,
    Delivery,
    Report,
    accept_loss,
    accepted_loss,
    business_today,
    check,
    content_of,
    date_problem,
    deliveries,
    delivery_before,
    inside,
    loaded_files,
    move_away,
    newest_loaded,
    parts,
    sort_out,
)
from src.utils import object_store
from src.utils.object_store import StoredFile

Part = tuple[int, str]  # plan year and state


def stored_deliveries() -> list[Delivery]:
    """What is in the landing zone. The load stops at a file in the wrong place, so this look stops there too."""
    try:
        return deliveries(object_store.list_files(LANDING))
    except RuntimeError as problem:
        sys.exit(f"The load would stop. {problem}")


def local_files(folder: Path) -> dict[Part, dict[str, bytes]]:
    """The files of a folder per year and state. Stops at a file for which the landing zone has no place."""
    found: dict[Part, dict[str, bytes]] = defaultdict(dict)
    for file in sorted(f for f in folder.rglob("*") if f.is_file()):
        inside = file.relative_to(folder).as_posix()
        place = Delivery.of(StoredFile(f"{LANDING}{folder.name}/{inside}", "", 0))
        if place is None:
            sys.exit(
                f"{inside} is in the wrong place, and the load would stop at it. "
                "Expected <year>/<state>/<file>.csv, for example 2027/AZ/plans.csv"
            )
        found[place.year, place.state][place.name] = file.read_bytes()
    return dict(sorted(found.items()))


def show(day: date, part: Part, report: Report) -> bool:
    """Prints what was found for one state and year. Returns whether the load would refuse it."""
    year, state = part
    accepted = accepted_loss(day, state, year)
    refused = bool(report.stops(accepted is not None))
    print(f"\n{state} {year}: {'BLOCKED' if refused else 'can be loaded'}")
    if accepted:
        print(f"  accepted by {accepted['by']} on {accepted['at'][:10]}")
    for title, found in (
        ("blocks", report.blocks), ("loss", report.losses), ("look at", report.look_at), ("fact", report.facts),
    ):  # fmt: skip
        for line in found:
            print(f"  {title:8} {line}")
    return refused


def accept(day: date, reports: Mapping[Part, Report], name: str) -> None:
    """Writes down who says that this delivery is right. A block can't be accepted."""
    if blocked := [f"{state} {year}" for (year, state), r in reports.items() if r.blocks]:
        sys.exit(
            f"\nNot accepted: {', '.join(blocked)} has a point marked 'blocks'. Only a loss can be accepted."
        )
    for (year, state), report in reports.items():
        accept_loss(day, state, year, name, report.losses)
    print(
        f"\n{name} accepts what is missing in the delivery of {day}: "
        + ", ".join(f"{s} {y}" for y, s in reports)
    )


def move_all(files: list[StoredFile], what: str) -> None:
    """Takes files out of the way. Those that were loaded stay: they are the proof of what we received."""
    loaded = loaded_files()
    files = [f for f in files if loaded.get(f.key) != f.etag]
    if not files:
        sys.exit(f"Nothing was moved. {what}")
    for file in files:
        print(f"Moved to {move_away(file)}")


def set_aside_day(day: date) -> None:
    """Takes a refused delivery out of the way, with everything else that lies in its folder.

    What was loaded stays. A file that was replaced after it was loaded is not what we loaded, so it goes too.
    """
    loaded = loaded_files()
    known, misplaced = sort_out(object_store.list_files(f"{LANDING}{day}/"))
    for (year, state), files in parts(known, day).items():
        foreign = [d.file for d in files.values() if loaded.get(d.file.key) != d.file.etag]
        never_loaded = [f for f in foreign if f.key not in loaded]
        if never_loaded and len(foreign) < len(files):
            sys.exit(
                f"{state} {year} was loaded for a part. Run dag_plan_feed again: it goes on with the other files."
            )
    move_all(
        [d.file for d in known] + misplaced,
        f"There are no files of {day}, or all of them were loaded, and those stay.",
    )


def set_aside_path(path: str) -> None:
    """Takes a file in the wrong place out of the way, or all such files in a folder. A file that is in its place
    stays: one file less makes a complete delivery incomplete."""
    _, misplaced = sort_out(object_store.list_files(LANDING))
    move_all(
        inside(misplaced, commonpath([path])),
        f"No file in the wrong place at {path}. A delivery as a whole is moved by its date.",
    )


def upload(day: date, content: Mapping[Part, Mapping[str, bytes]]) -> None:
    if object_store.list_files(f"{LANDING}{day}/"):
        sys.exit(
            f"\nThere already is a delivery of {day}. Files that were loaded never change: use a new date."
        )
    for (year, state), files in content.items():
        for name, body in files.items():
            object_store.put(f"{LANDING}{day}/{year}/{state}/{name}.csv", body)
    print(f"\nStored {sum(map(len, content.values()))} files. Load them with: run.cmd run dag_plan_feed")


def look(day: date, content: Mapping[Part, Mapping[str, bytes]], is_new: bool) -> dict[Part, Report]:
    """All rules for every state and year. In a stored delivery the files that were loaded must still be the same."""
    stored = stored_deliveries()
    loaded = loaded_files()
    newest, today = newest_loaded(loaded), business_today()
    reports = {}
    for (year, state), files in content.items():
        report = check(files, content_of(delivery_before(stored, day, year, state)))
        here = [d for d in stored if not is_new and (d.delivered, d.year, d.state) == (day, year, state)]
        was_loaded = any(d.file.key in loaded for d in here)
        # One that was loaded may be older than the newest: others came after it
        if problem := date_problem(day, None if was_loaded else newest.get((year, state)), today):
            take_back = f". It was loaded, so take it back: {TAKE_BACK} {day}" if was_loaded else ""
            report.blocks.append(problem + take_back)
        for d in here:
            if loaded.get(d.file.key, d.file.etag) != d.file.etag:
                report.blocks.append(
                    f"{d.name}.csv was loaded before, and now has other content. Move it away with --set-aside {day}"
                )
        reports[year, state] = report
    return reports


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("folder", nargs="?", type=Path, help="folder named after the delivery date")
    where.add_argument("--stored", metavar="DATE", help="a delivery that is already in the landing zone")
    where.add_argument(
        "--set-aside", metavar="DATE|PATH", help="move a refused delivery or a misplaced file out of the way"
    )
    parser.add_argument("--upload", action="store_true", help="store the files if nothing blocks the load")
    parser.add_argument("--accept-loss-by", metavar="NAME", help="who says that the losses are right")
    args = parser.parse_args()
    if args.accept_loss_by is not None and not args.accept_loss_by.strip():
        parser.error("--accept-loss-by needs the name of a person")
    if args.set_aside and (args.upload or args.accept_loss_by):
        parser.error("--set-aside can't be combined with other options")
    return args


def day_of(text: str) -> date | None:
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def set_aside(what: str) -> None:
    if day := day_of(what):
        set_aside_day(day)
    elif what.startswith(LANDING):
        set_aside_path(what)
    else:
        sys.exit(f"Give --set-aside a delivery date or a path that starts with {LANDING}, not {what!r}")


def main() -> int:
    args = arguments()
    if args.set_aside:
        set_aside(args.set_aside)
        return 0
    name = args.stored or args.folder.name
    if (day := day_of(name)) is None:
        sys.exit(f"The folder must be named after the delivery date, for example 2027-03-01, not {name!r}")
    if args.stored:
        there = parts(stored_deliveries(), day)
        content = {part: content_of(files) for part, files in there.items()}
    else:
        content = local_files(args.folder)
    if not content:
        sys.exit("No files found. Expected <date>/<year>/<state>/<file>.csv")

    reports = look(day, content, is_new=not args.stored)
    if args.accept_loss_by:
        accept(day, reports, args.accept_loss_by.strip())
    refused = [show(day, part, report) for part, report in reports.items()]
    if any(refused):
        print(
            "\nThe load would refuse this delivery. Solve the points marked 'blocks', and judge those marked 'loss'."
        )
        return 1
    if args.upload and args.folder:
        upload(day, content)
    return 0


if __name__ == "__main__":
    sys.exit(main())
