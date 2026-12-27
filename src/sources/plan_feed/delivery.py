"""What a vendor delivery has to look like before anything of it is loaded.

The vendor always sends everything about a state and plan year, in nine files. So a file that was cut off looks exactly like
plans, prices or addresses that were withdrawn, and a load would believe it. The job that loads a delivery and the tool that
looks at one before it is stored (`tools/check_delivery.py`) both use the rules in this file.

Plain Python on purpose: the files of one state are a few megabytes, and the tool runs where there is no Spark.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from posixpath import commonpath
from typing import Any
from zoneinfo import ZoneInfo

from src.sources.plan_feed.benefit_text import parse_amount, parse_share, split_networks
from src.sources.plan_feed.schema import (
    AGE_COLUMNS,
    BENEFIT_COLUMNS,
    CHILD_ONLY,
    CONVERTED,
    FILES,
    KEYS,
    MEDICAL_LIMITS,
    METAL_LEVELS,
)
from src.utils import object_store, settings
from src.utils.object_store import StoredFile
from src.utils.postgres import query
from src.utils.refusal import RefusedError
from src.utils.run_log import get_state, set_state

Line = dict[str, str]
Lines = list[Line]
LANDING = "plan_feed/"
# How to start the tool that helps with a delivery. Every message that needs it says so in full, to be copied.
TOOL = "docker compose --profile jobs run --rm --no-deps tools-job tools.check_delivery"
TAKE_BACK = (
    "docker compose --profile jobs run --rm --no-deps spark-job src/sources/plan_feed/job_take_back.py"
)
REFUSED = "refused/"
PATH = re.compile(r"plan_feed/(\d{4}-\d\d-\d\d)/(\d{4})/([A-Z]{2})/(\w+)\.csv")

LARGEST_LOSS = 0.30  # the check on the cleaned plans stops at the same share
# Files that may not shrink more than this. Addresses are geography: they hardly ever change.
FEWER_LINES = {"pricings": LARGEST_LOSS, "service_area_zip_counties": LARGEST_LOSS, "zip_counties": 0.10}
UNKNOWN_ADDRESSES = 0.10
# What silver can convert. Rather too strict than too loose: what gets through here and then fails stops every night.
READABLE = {
    kind: re.compile(form, re.ASCII)
    for kind, form in {
        "yes or no": r"(?i:true|false|t|f|yes|no|y|n|1|0)",
        "a whole number": r"\d{1,9}",
        "a number": r"-?\d{1,9}(\.\d+)?",
        "an amount": r"\d{1,8}(\.\d{1,2}0*)?",  # silver would round anything finer
        "a date": r"\d{4}-\d\d-\d\d",
        "a moment": r"\d{4}-\d\d-\d\d([T ]\d\d:\d\d:\d\d(\.\d{1,6})?(Z|[+-](0\d|1[0-4]):[0-5]\d)?)?",
    }.items()
}
PRICE_MOVE = 0.25


# ---------------------------------------------------------------------- which files there are
@dataclass(frozen=True)
class Delivery:
    """One file of a delivery."""

    file: StoredFile
    delivered: date
    year: int
    state: str
    name: str

    @classmethod
    def of(cls, file: StoredFile) -> Delivery | None:
        found = PATH.fullmatch(file.key)
        if found is None:
            return None
        try:
            delivered = date.fromisoformat(found[1])
        except ValueError:  # 31 February
            return None
        return cls(file, delivered, int(found[2]), found[3], found[4])


def sort_out(files: Iterable[StoredFile]) -> tuple[list[Delivery], list[StoredFile]]:
    """The files of deliveries, and those that the load can't place."""
    known, misplaced = [], []
    for file in files:
        delivery = Delivery.of(file)
        if delivery is None or delivery.name not in FILES:
            misplaced.append(file)
        else:
            known.append(delivery)
    return known, misplaced


def deliveries(files: Iterable[StoredFile]) -> list[Delivery]:
    """The files in the landing zone. One in the wrong place stops everything: nobody would miss it otherwise."""
    known, misplaced = sort_out(files)
    if misplaced:
        first = misplaced[0]
        problem = (
            f"Unexpected file {first.key}. Expected plan_feed/<date>/<year>/<state>/<file>.csv"
            if Delivery.of(first) is None
            else f"Unknown vendor file {first.key}. Do we want it? Then add it to plan_feed/schema.py first"
        )
        others = f", and {len(misplaced) - 1} more" if len(misplaced) > 1 else ""
        # The file itself, or the smallest folder with all of them. Files that are in their place stay there.
        path = commonpath([f.key for f in misplaced])
        raise RefusedError(f'{problem}{others}. To move it out of the way: {TOOL} --set-aside "{path}"')
    return known


def inside(files: Iterable[StoredFile], path: str) -> list[StoredFile]:
    """The file with this path, or everything in this folder. Not what only starts with the same letters."""
    return [f for f in files if commonpath([f.key, path]) == path]


def parts(stored: Iterable[Delivery], day: date) -> dict[tuple[int, str], dict[str, Delivery]]:
    """The files of one delivery day, per plan year and state."""
    found: dict[tuple[int, str], dict[str, Delivery]] = defaultdict(dict)
    for d in stored:
        if d.delivered == day:
            found[d.year, d.state][d.name] = d
    return dict(sorted(found.items()))


def loaded_files() -> dict[str, str]:
    """Path and checksum of every file that was loaded."""
    sql = "SELECT path, etag FROM ops.loaded_file WHERE pipeline = 'plan_feed'"
    return dict(query(settings.ops_db(), sql))


def newest_loaded(loaded: Iterable[str]) -> dict[tuple[int, str], date]:
    """The day of the last delivery that was loaded, per plan year and state."""
    # A path starts with the date, so the last one is the newest.
    known = [d for path in sorted(loaded) if (d := Delivery.of(StoredFile(path, "", 0)))]
    return {(d.year, d.state): d.delivered for d in known}


def business_today() -> date:
    return datetime.now(ZoneInfo(settings.BUSINESS_TIME_ZONE)).date()


def date_problem(day: date, newest: date | None, today: date) -> str | None:
    """Can a delivery of this day be loaded after the newest one that was? The newest date wins, so a wrong year would
    shut out every correction until that year comes."""
    latest = today + timedelta(days=1)  # whoever stores it may live where tomorrow has already begun
    if day > latest:
        return f"dated {day}, and today is {today}, so the year may be wrong"
    if newest is None or newest <= day:
        return None
    problem = f"older than the delivery of {newest}, which is already loaded"
    if newest > latest:
        problem += f". That one is dated in the future, so take it back first: {TAKE_BACK} {newest}"
    return problem


def move_away(file: StoredFile) -> str:
    """Moves a file to refused/..., where the load doesn't look. Returns its new place."""
    target = f"{REFUSED}{file.key}"
    if any(f.key == target and f.etag != file.etag for f in object_store.list_files(target)):
        target += f".{file.etag[:8]}"  # a file with this name was refused before, and stays as it is
    object_store.put(target, object_store.get(file.key))
    # Exactly this file. `delete_prefix` would take along every file whose name starts the same.
    object_store.client().delete_object(Bucket=settings.storage().landing_bucket, Key=file.key)
    return target


def content_of(files: Mapping[str, Delivery]) -> dict[str, bytes]:
    return {name: object_store.get(d.file.key) for name, d in files.items()}


def delivery_before(stored: Iterable[Delivery], day: date, year: int, state: str) -> dict[str, Delivery]:
    """The newest older delivery for the same state and year that is complete, or nothing."""
    older: dict[date, dict[str, Delivery]] = defaultdict(dict)
    for d in stored:
        if (d.year, d.state) == (year, state) and d.delivered < day:
            older[d.delivered][d.name] = d
    complete = [d for d, files in older.items() if set(files) == set(FILES)]
    return older[max(complete)] if complete else {}


# ---------------------------------------------------------------------- the rules
@dataclass
class Report:
    blocks: list[str] = field(default_factory=list)  # loading this would do damage
    losses: list[str] = field(default_factory=list)  # much less than last time: a person may accept it
    look_at: list[str] = field(default_factory=list)  # can be loaded, but somebody should know
    facts: list[str] = field(default_factory=list)

    def stops(self, accepted: bool = False) -> list[str]:
        """The reasons not to load this delivery. Somebody who knows better can accept a loss, never a block."""
        return self.blocks if accepted else self.blocks + self.losses


def lines_of(name: str, content: bytes, report: Report) -> Lines:
    """The lines of a file, without spaces around the values. Problems with its shape go to the report."""
    try:
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""))
        have, want = set(reader.fieldnames or ()), set(FILES[name])
        lines = list(reader)
    except (UnicodeDecodeError, csv.Error) as error:
        report.blocks.append(f"{name}: this can't be read as a CSV file ({error})")
        return []
    if have - want:
        report.blocks.append(
            f"{name}: new columns {sorted(have - want)}. Find out what they mean, then add them to schema.py"
        )
    if want - have:
        report.blocks.append(f"{name}: missing columns {sorted(want - have)}")
    if not lines:
        report.blocks.append(f"{name}: the file has no lines")
    if odd := sum(None in line or None in line.values() for line in lines):
        report.blocks.append(f"{name}: {odd} lines have too few or too many values. Was the file cut off?")
        return []
    return [{column: value.strip() for column, value in line.items()} for line in lines]


def usable_lines(name: str, lines: Lines, report: Report) -> Lines:
    """The lines that the load keeps. The bronze job refuses the same ones, see `keep_valid` there."""
    by_key: dict[tuple[str, ...], Lines] = defaultdict(list)
    for line in lines:
        by_key[tuple(line[k] for k in KEYS[name])].append(line)
    without = sum(len(same) for key, same in by_key.items() if not all(key))
    kept, twice, contradicting = [], 0, []
    for key, same in by_key.items():
        if not all(key):
            continue
        if all(line == same[0] for line in same):
            kept.append(same[0])
            twice += len(same) - 1
        else:
            contradicting.append(key)
    if without or twice:
        report.look_at.append(
            f"{name}: {without} lines without a key and {twice} repeated lines will be refused"
        )
    if contradicting:
        report.look_at.append(
            f"{name}: {len(contradicting)} times two lines say something different about the same thing, for example "
            f"{' '.join(contradicting[0])}. Nobody knows which one is right, so all of them will be refused"
        )
    return kept


def can_be_read(text: str, kind: str) -> bool:
    if not READABLE[kind].fullmatch(text):
        return False
    try:
        return kind not in ("a date", "a moment") or bool(datetime.fromisoformat(text[:19]))
    except ValueError:  # 30 February
        return False


def check_values(files: Mapping[str, Lines], report: Report) -> None:
    """One value that Spark can't convert would stop the cleaning of all states, every night."""
    for name, kinds in CONVERTED.items():
        unread = []
        for kind, columns in kinds.items():
            for column in columns:
                different = {line[column] for line in files[name]} - {""}
                if bad := {value for value in different if not can_be_read(value, kind)}:
                    unread += [(column, line, kind) for line in files[name] if line[column] in bad]
        if unread:
            column, line, kind = unread[0]
            where = sorted({c for c, _, _ in unread})
            report.blocks.append(
                f"{name}: {len(unread)} values can't be read, in {', '.join(where[:5])}{' and others' if len(where) > 5 else ''}. "
                f"For example {column} of {' '.join(line[k] for k in KEYS[name])} is {line[column]!r}, and should be {kind}"
            )


def amount(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return 0.0


def can_be_sold(plan: Line) -> bool:
    """The plans that `job_silver_plans.py` keeps."""
    return (
        plan["level"] in METAL_LEVELS
        and plan["covered_ages"].lower() != CHILD_ONLY
        and all(parse_amount(plan[c]) is not None for c in MEDICAL_LIMITS.values())
    )


def check_prices(files: Mapping[str, Lines], plans: Lines, report: Report) -> None:
    """Can every plan be bought somewhere? A price counts where the plan is sold and the address has a rating area."""
    rating_area = {(z["county_id"], z["zip_code_id"]): z["rating_area_id"] for z in files["zip_counties"]}
    sold_in: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for s in files["service_area_zip_counties"]:
        sold_in[s["service_area_id"]].add((s["county_id"], s["zip_code_id"]))
    areas_of = {area: {rating_area.get(a) for a in addresses} for area, addresses in sold_in.items()}
    priced_in: dict[str, set[str]] = defaultdict(set)
    for p in files["pricings"]:
        if any(amount(p[c]) > 0 for c in AGE_COLUMNS):
            priced_in[p["plan_id"]].add(p["rating_area_id"])

    nowhere, unpriced, elsewhere = [], [], []
    for plan in plans:
        sold, priced = areas_of.get(plan["service_area_id"]), priced_in.get(plan["id"])
        if not sold:
            nowhere.append(plan["id"])
        elif not priced:
            unpriced.append(plan["id"])
        elif not sold & priced:
            elsewhere.append(plan["id"])
    for found, problem in (
        (unpriced, "have no price"),
        (nowhere, "are sold at no address"),
        (elsewhere, "have no price at any address where they are sold"),
    ):
        if found:
            report.blocks.append(f"plans: {len(found)} plans {problem}, for example {min(found)}")

    addresses = set().union(*(sold_in[area] for area in {p["service_area_id"] for p in plans} & set(sold_in)))
    if unknown := addresses - set(rating_area):
        line = (
            f"zip_counties: {len(unknown)} of {len(addresses)} addresses where plans are sold are missing "
            f"({share(len(unknown), len(addresses))}). Without them there is no price"
        )
        (report.losses if len(unknown) > len(addresses) * UNKNOWN_ADDRESSES else report.look_at).append(line)


def share(part: int, whole: int) -> str:
    return f"{part / whole:.1%}" if whole else "none"


def check_content(files: Mapping[str, Lines], report: Report) -> None:
    """Do the nine files fit together, and can their text be read?"""
    check_values(files, report)
    plans, prices = files["plans"], files["pricings"]
    good = [p for p in plans if can_be_sold(p)]
    if not good:
        report.blocks.append(
            f"plans: none of the {len(plans)} plans has a level and yearly limits that we can read"
        )
    if refused := [p["id"] for p in plans if not can_be_sold(p) and p["covered_ages"].lower() != CHILD_ONLY]:
        report.look_at.append(
            f"plans: {len(refused)} without a readable level, deductible or yearly maximum, for example "
            f"{min(refused)}. Refused"
        )
    if unknown := {p["plan_id"] for p in prices} - {p["id"] for p in plans}:
        report.look_at.append(
            f"pricings: {len(unknown)} plans that are not in plans.csv, for example {min(unknown)}. Refused"
        )
    check_prices(files, good, report)
    texts = Counter(p[c] for p in plans for c in BENEFIT_COLUMNS if p[c])
    unread = {t: n for t, n in texts.items() if parse_share(split_networks(t)[0]).is_not_applicable}
    if unread:
        worst = max(unread, key=lambda t: unread[t])
        report.look_at.append(
            f"plans: {len(unread)} of {len(texts)} different benefit texts are not understood, most often {worst!r}"
        )
    if empty := sorted(c for c in BENEFIT_COLUMNS if not any(p[c] for p in plans)):
        report.look_at.append(f"plans: benefits without any text: {', '.join(empty)}")
    report.facts.append(
        f"{len(plans)} plans, {len(prices)} price lines, {len(files['zip_counties'])} addresses, "
        f"{len(texts)} different benefit texts"
    )


def average_price(prices: Lines, plans: set[str]) -> float:
    values = [amount(p["age_40"]) for p in prices if p["plan_id"] in plans and p["age_40"]]
    return sum(values) / len(values) if values else 0.0


def compare(files: Mapping[str, Lines], before: Mapping[str, Lines], report: Report) -> None:
    """What changed since the last delivery for the same state and year?"""
    old, new = ({p["id"]: p for p in f["plans"] if can_be_sold(p)} for f in (before, files))
    gone, added, both = old.keys() - new.keys(), new.keys() - old.keys(), old.keys() & new.keys()
    compared = [c for c in FILES["plans"] if c != "updated_at"]
    changed = [p for p in both if any(old[p].get(c, "") != new[p][c] for c in compared)]
    report.facts.append(
        f"compared with the last delivery: {len(added)} plans added, {len(gone)} withdrawn, {len(changed)} changed"
    )
    if len(gone) > len(old) * LARGEST_LOSS:
        report.losses.append(
            f"plans: {len(gone)} of {len(old)} plans ({share(len(gone), len(old))}) disappeared. Is the file complete?"
        )
    elif gone:
        report.look_at.append(
            f"plans: withdrawn {', '.join(sorted(gone)[:5])}{' and others' if len(gone) > 5 else ''}"
        )
    for name, allowed in FEWER_LINES.items():
        was, now = len(before[name]), len(files[name])
        if now < was * (1 - allowed):
            report.losses.append(
                f"{name}: {now} lines, against {was} last time ({share(was - now, was)} fewer). Is the file complete?"
            )
    was_price, now_price = average_price(before["pricings"], both), average_price(files["pricings"], both)
    if was_price and abs(now_price / was_price - 1) > PRICE_MOVE:
        report.look_at.append(
            f"pricings: the same plans cost {now_price / was_price - 1:+.0%} on average at age 40"
        )


def check(content: Mapping[str, bytes], before: Mapping[str, bytes] | None) -> Report:
    """All rules for one state and year."""
    report = Report()
    if missing := set(FILES) - set(content):
        report.blocks.append(f"files missing: {', '.join(sorted(missing))}")
    if unknown := set(content) - set(FILES):
        report.blocks.append(f"files we don't know: {', '.join(sorted(unknown))}")
    lines = {name: lines_of(name, body, report) for name, body in content.items() if name in FILES}
    if report.blocks:
        return report  # the other rules need complete files
    files = {name: usable_lines(name, found, report) for name, found in lines.items()}
    check_content(files, report)
    if before:
        ignored = Report()  # what was wrong with the last delivery is no news
        old = {
            name: usable_lines(name, lines_of(name, body, ignored), ignored) for name, body in before.items()
        }
        compare(files, old, report)
    else:
        report.facts.append("the first delivery for this state and year: nothing to compare with")
    return report


# ---------------------------------------------------------------------- a person accepts a loss
def _acceptance(day: date | str, state: str, year: int) -> str:
    return f"accepted_loss {day} {state} {year}"


def accept_loss(day: date | str, state: str, year: int, by: str, losses: list[str]) -> None:
    """Somebody says that this delivery really has less than the one before. It counts for this delivery only."""
    value = {"by": by, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "losses": losses}
    set_state(_acceptance(day, state, year), json.dumps(value))


def accepted_loss(day: date | str, state: str, year: int) -> dict[str, Any] | None:
    """Who accepted the loss in this delivery, and when. Nothing once it has been used."""
    value = json.loads(get_state(_acceptance(day, state, year)) or "null")
    return None if value is None or "used_at" in value else value


def use_acceptance(day: date | str, state: str, year: int) -> None:
    """After the delivery passed all checks its acceptance is over: a later mistake needs a new one."""
    if value := accepted_loss(day, state, year):
        used = {**value, "used_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        set_state(_acceptance(day, state, year), json.dumps(used))
