"""Checks that the generated data looks like the real thing, and writes down the result.

Every check compares a number with a range. The build fails if one is out of range, so nobody can change a
setting and quietly end up with unrealistic data. The checks calculate for themselves, see rules.py. Only the published
prices (KFF) and the usual pay of an industry come from the generator: they are what it aims at, not a calculation.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from tools.data_generator import rules
from tools.data_generator.plans import KFF_TARGETS
from tools.data_generator.settings import MARITAL_STATUS_ADDED, ROOT, at
from tools.data_generator.simulation import World

METALS = ("Bronze", "Silver", "Gold", "Platinum", "Catastrophic")


@dataclass(frozen=True)
class Check:
    topic: str
    name: str
    value: float
    low: float
    high: float
    source: str = "Design choice"

    @property
    def passed(self) -> bool:
        return self.low <= self.value <= self.high


def broken_references(world: World) -> int:
    """Rows whose foreign key points at nothing."""
    sql = (ROOT / "src/sources/hr/ddl/schema.sql").read_text(encoding="utf-8")
    missing = 0
    for table, body in re.findall(r'CREATE TABLE "?([\w.]+)"? \((.*?)\n\);', sql, re.S):
        if table not in world.store.current:
            continue
        links = re.findall(r'^\s+(\w+)\s+uuid.*REFERENCES "?(\w+)"? \(id\)', body, re.M)
        links += [
            (c, t) for c, t in re.findall(r'FOREIGN KEY \((\w+)[^)]*\)\s+REFERENCES "?(\w+)"? \(id', body)
        ]
        for column, parent in links:
            keys = {k[0] for k in world.store.current[parent]}
            missing += sum(
                r[column] is not None and r[column] not in keys for r in world.store.current[table].values()
            )
    return missing


def checks(world: World) -> Iterator[Check]:
    s, now = world.settings, world.store.current
    full = s.employees >= 5000  # shares are only stable in the full data set
    employees, periods, benefits = (
        list(now["employee"].values()),
        list(now["onboarding_period"].values()),
        list(now["benefit"].values()),
    )

    yield Check("Size", "Employees", len(employees), s.employees, s.employees, "Setting")
    yield Check("Size", "Employers", len(now["employer"]), s.employers, s.employers, "Setting")
    yield Check("Integrity", "Foreign keys pointing at nothing", broken_references(world), 0, 0)
    empty = [
        f"{t}.{c}"
        for t, rows in now.items()
        if rows
        for c in world.store.columns[t]
        if all(r[c] is None for r in rows.values())
    ]
    if full:
        yield Check("Integrity", "Columns without a single value", len(empty), 0, 0)
        yield Check("Integrity", "Tables with fewer than 6 rows", sum(len(r) < 6 for r in now.values()), 0, 0)

    ages = [rules.age_on(date.fromisoformat(e["date_of_birth"]), s.end_date) for e in employees]
    yield Check("People", "Youngest employee", min(ages), 18, 25)
    yield Check("People", "Oldest employee", max(ages), 50, 75)
    yield Check(
        "People", "Median age", statistics.median(ages), 36, 46, "US workforce median is about 42 (BLS)"
    )
    sizes = Counter(i["period_id"] for i in now["insured"].values())
    yield Check("People", "Largest household", max(sizes.values()), 2, 6)
    yield Check("People", "Average household", statistics.mean(sizes.values()), 1.5, 2.4)
    yield Check(
        "Privacy",
        "SSNs that could be real",
        sum(not e["ssn"].startswith("666-") for e in employees),
        0,
        0,
        "SSA never issues 666",
    )
    yield Check(
        "Privacy",
        "Provider numbers that could be real",
        sum(rules.could_be_a_real_npi(p["npi"]) for p in now["provider_preference"].values()),
        0,
        0,
        "Wrong check digit",
    )
    yield Check(
        "Privacy",
        "Phone numbers that could be real",
        sum("555-01" not in (e["phone"] or "555-01") for e in employees),
        0,
        0,
        "555-01xx is reserved for fiction",
    )

    if full:
        ratio = []
        for employer in world.employers.all:
            pay = [
                e["salary"]
                for e in employees
                if e["employer_id"] == employer.id and e["employment_type"] == "FULL_TIME"
            ]
            if len(pay) >= 30:
                ratio.append(statistics.median(pay) / employer.industry.salary)
        yield Check(
            "Pay",
            "Median pay compared with the industry",
            statistics.median(ratio),
            0.90,
            1.12,
            "Industry figures in reference_lists.py",
        )
        gone = sum(e["termination_date"] is not None for e in employees) / len(employees)
        yield Check("People", "Share who left", gone, 0.10, 0.25)
        big = sorted(Counter(e["employer_id"] for e in employees).values(), reverse=True)
        yield Check(
            "Size",
            "Share of employees at the 20 largest employers",
            sum(big[:20]) / len(employees),
            0.35,
            0.75,
        )

        submitted = [b["submitted_at"] for b in benefits if b["submitted_at"]]
        yield Check(
            "Enrollment",
            "Submitted in November or December",
            sum(m.month >= 11 for m in submitted) / len(submitted),
            0.70,
            0.95,
        )
        yield Check("Enrollment", "Waived", sum(p["is_waived"] for p in periods) / len(periods), 0.12, 0.22)
        decided = {b["period_id"] for b in benefits if b["submitted_at"]}
        yield Check(
            "Enrollment",
            "Election windows that should be closed",
            sum(
                p["is_active"]
                and (
                    p["is_waived"]
                    or p["id"] in decided
                    or p["onboarding_until"] < str(world.settings.end_date)
                )
                for p in periods
            ),
            0,
            0,
            "Closed by a decision or by the deadline",
        )
        started = {b["period_id"] for b in benefits}
        yield Check(
            "Enrollment",
            "Never answered",
            sum(p["id"] not in started and not p["is_waived"] for p in periods) / len(periods),
            0.03,
            0.16,
        )
        yield Check(
            "Enrollment",
            "Left in the cart",
            sum(b["status"] == "IN_CART" for b in benefits) / len(benefits),
            0.01,
            0.08,
        )
        medical = [b for b in benefits if b["benefit_type"] == "MAJOR_MEDICAL"]
        metals = Counter(m for b in medical for m in METALS if m in b["plan_name"])
        for metal, low, high in (("Bronze", 0.20, 0.55), ("Silver", 0.15, 0.50), ("Gold", 0.10, 0.45)):
            yield Check("Enrollment", f"Chose {metal.lower()}", metals[metal] / len(medical), low, high)
        paid = [float(b["employer_monthly_contribution"]) / float(b["premium"]) for b in medical]
        yield Check(
            "Enrollment", "Share of the premium paid by the employer", statistics.mean(paid), 0.45, 0.85
        )
        carrier_share = Counter(b["carrier_name"] for b in medical).most_common(1)[0][1] / len(medical)
        yield Check("Enrollment", "Share of the largest carrier", carrier_share, 0.12, 0.45)

    yield from rule_checks(world)
    if full:
        yield from share_checks(world)

    early = sum(
        c.table == "employee" and "marital_status" in c.values and c.at < at(MARITAL_STATUS_ADDED)
        for c in world.store.changes
    )
    yield Check("History", "Marital status used before it existed", early, 0, 0)
    pairs = zip(world.store.changes, world.store.changes[1:], strict=False)
    yield Check("History", "Changes out of time order", sum(b.at < a.at for a, b in pairs), 0, 0)
    yield Check("History", "Events after the end date", sum(c.at >= s.end for c in world.store.changes), 0, 0)

    for (state, year), targets in KFF_TARGETS.items():
        if state not in s.states:
            continue
        found = average_prices(world, state, year)
        for label, value, target in zip(
            ("cheapest bronze", "cheapest silver", "second silver", "cheapest gold"),
            found,
            targets,
            strict=True,
        ):
            yield Check(
                "Prices",
                f"{state} {year} {label}, $ at age 40",
                round(value, 2),
                target * 0.99,
                target * 1.01,
                f"KFF: ${target}",
            )
    for state in s.states:
        for year in (2026, 2027):
            offered = [
                sum(p.rating_area in plan.areas for plan in world.feed.plans[state, year])
                for p in world.geography.by_state[state]
            ]
            if full:
                yield Check("Plans", f"{state} {year} fewest plans at any address", min(offered), 25, 150)
    plans = [p for group in world.feed.plans.values() for p in group]
    yield Check(
        "Plans",
        "Plans above the legal out-of-pocket limit",
        rules.above_the_legal_maximum(plans),
        0,
        0,
        "CMS",
    )
    yield Check(
        "Plans",
        "Plans with a deductible above their maximum",
        sum(p.deductible > p.out_of_pocket_max for p in plans),
        0,
        0,
    )
    worst = rules.distance_from_the_age_curve(plans)
    yield Check("Prices", "Largest distance from the federal age curve", worst, 0, 0.001, "HHS")


def rule_checks(world: World) -> Iterator[Check]:
    """Rules of law and common sense. Each counts the rows that break one, so only 0 is good."""
    plans = [p for group in world.feed.plans.values() for p in group]
    for topic, name, broken, source in (
        ("Coverage", "Employees with two medical plans on one day", rules.two_plans_on_one_day(world), "A new plan replaces the old one"),
        ("Coverage", "Plans still in force after somebody left", rules.covered_after_leaving(world), "Ends with the month"),
        ("Coverage", "Eligible, but left before the first eligible day", rules.eligible_after_leaving(world), "Never eligible"),
        ("Coverage", "Applications still open for people who left", rules.still_in_progress_for_leavers(world), "Cancelled or ended"),
        ("Coverage", "Plans that started before they were chosen", rules.started_before_the_choice(world), "First of the month after the choice"),
        ("Coverage", "Plans chosen after the window had closed", rules.chosen_after_the_deadline(world), "Midnight in the US"),
        ("Coverage", "Windows opened on or after the start of coverage", rules.opened_after_the_start(world), "As above"),
        ("Coverage", "Decided without opening the application", rules.decided_without_looking(world), "Common sense"),
        ("Coverage", "Children covered after the month of their 26th birthday", rules.children_covered_too_long(world), "45 CFR 147.120"),
        ("Coverage", "Employees who wait more than 90 days", rules.waited_too_long(world), "26 CFR 54.9815-2708"),
        ("Prices", "Premiums that differ from the price list", rules.wrong_premiums(world), "45 CFR 147.102: tobacco, three children"),
        ("Enrollment", "On a parent's plan at 26 or older", rules.parents_plan_too_old(world), "45 CFR 147.120"),
        ("Enrollment", "On a spouse's plan without a spouse", rules.spouses_plan_without_spouse(world), "Common sense"),
        ("Enrollment", "On Medicare because of age before 65", rules.medicare_too_young(world), "Medicare starts at 65"),
        ("Pay", "Employees below the minimum wage of their state and year", rules.underpaid(world), "US Department of Labor and the states"),
        ("People", "Hired before their 18th birthday", rules.hired_too_young(world), "Design choice"),
        ("People", "Hired before the company existed", rules.hired_before_the_company(world), "Common sense"),
        ("People", "Pregnant men, children or people over 50", rules.impossible_pregnancies(world), "Common sense"),
        ("People", "Employees who don't fit the definition of their class", rules.outside_their_class(world), "Definition of the employer"),
        ("Size", "Employers wrongly marked as large or small", rules.wrong_large_employer_marks(world), "26 CFR 54.4980H-2"),
        ("Size", "Odd or double company names", rules.odd_company_names(world), "Design choice"),
        ("Plans", "Plans with a wrong HSA mark", rules.wrong_hsa_flags(plans), "IRS Notice 2026-5, Rev. Proc. 2025-19 and 2026-24"),
    ):  # fmt: skip
        yield Check(topic, name, broken, 0, 0, source)


def share_checks(world: World) -> Iterator[Check]:
    """Things that must happen now and then, but not to everybody. Only the full data set is big enough for this."""
    employees = world.store.current["employee"].values()
    pregnant = sum(e["is_pregnant"] and e["termination_date"] is None for e in employees)
    decided, seen = rules.decisions(world), rules.logins(world)
    deciding, missed = rules.without_an_answer(world)
    for topic, name, value, low, high, source in (
        ("People", "Share hired on the busiest day of the year", rules.busiest_hiring_day(world), 0.002, 0.012, "1 in 365 is 0.003"),
        ("People", "Hired on a Saturday or Sunday", rules.on_a_weekend(world, "hire_date"), 0.001, 0.08, "Design choice, 2 of 7 days is 0.286"),
        ("People", "Last working day on a Saturday or Sunday", rules.on_a_weekend(world, "termination_date"), 0.001, 0.08, "Design choice"),
        ("People", "Largest pile of one age, compared with the ages around it", rules.pile_of_one_age(world), 1, 2.5, "Nobody is made older or younger to fit"),
        ("Pay", "Full-time staff with a salary: big changes in pay that went up", rules.went_up(world), 0.6, 0.95, "Design choice"),
        ("Pay", "Raise that comes with a promotion", rules.raise_of_a_promotion(world), 0.08, 0.18, "Design choice"),
        ("People", "Employees known to be pregnant", pregnant, 5, 120, "Design choice"),
        ("Enrollment", "Of 65 and older: no, because of Medicare", rules.says_no_because_of_medicare(world), 0.75, 0.97, "Design choice"),
        ("Enrollment", "Partners of 65 and older on the plan", rules.old_partners_on_the_plan(world), 0.0, 0.2, "Design choice"),
        ("Behaviour", "Decisions on a Saturday or Sunday", rules.at_the_weekend(world, decided), 0.08, 0.16, "Design choice, 2 of 7 days is 0.286"),
        ("Behaviour", "Logins on a Saturday or Sunday", rules.at_the_weekend(world, seen), 0.08, 0.16, "Design choice"),
        ("Behaviour", "Decisions between 23:00 and 6:00", rules.at_night(world, decided), 0.001, 0.03, "Design choice, clock of the state"),
        ("Behaviour", "Logins between 23:00 and 6:00", rules.at_night(world, seen), 0.001, 0.03, "Design choice, clock of the state"),
        ("Behaviour", "Decisions in the last three days of the window", rules.in_the_last_three_days(world), 0.25, 0.50, "Design choice"),
        ("Behaviour", "Still deciding: has logged in", rules.have_logged_in(deciding), 0.35, 0.65, "Design choice"),
        ("Behaviour", "Still deciding: has saved something", rules.have_saved_something(world, deciding), 0.30, 0.65, "Design choice"),
        ("Behaviour", "Missed the deadline: had logged in", rules.have_logged_in(missed), 0.30, 0.70, "Design choice"),
        ("Enrollment", "Share in a class without an allowance", rules.without_allowance(world), 0.01, 0.07, "Design choice"),
    ):  # fmt: skip
        yield Check(topic, name, value, low, high, source)


def average_prices(world: World, state: str, year: int) -> tuple[float, float, float, float]:
    """Averages over the state's places, weighted by population, as the published figures are."""
    places, plans = world.geography.by_state[state], world.feed.plans[state, year]
    total = sum(p.weight for p in places)

    def average(metals: tuple[str, ...], rank: int) -> float:
        by_area = {
            area: sorted(p.prices[area][40] for p in plans if p.metal in metals and area in p.areas)[rank]
            for area in {p.rating_area for p in places}
        }
        return float(sum(p.weight * by_area[p.rating_area] for p in places) / total)

    return (
        average(("bronze", "expanded_bronze"), 0),
        average(("silver",), 0),
        average(("silver",), 1),
        average(("gold",), 0),
    )


def write_report(world: World, results: list[Check], counts: dict[str, dict[str, int]], path: Path) -> None:
    lines = [
        "# Data profile", "",
        "Written by the data generator. Every value is compared with a range, and the build fails if one is outside.", "",
        f"Seed {world.settings.seed}. History ends on {world.settings.end_date}.", "",
        f"**{sum(c.passed for c in results)} of {len(results)} checks passed.**", "",
        "| Topic | Check | Value | Allowed | Basis | Result |", "|---|---|---|---|---|---|",
    ]  # fmt: skip
    for c in results:
        value = f"{c.value:,.3f}".rstrip("0").rstrip(".") if isinstance(c.value, float) else f"{c.value:,}"
        lines.append(
            f"| {c.topic} | {c.name} | {value} | {c.low:,g} to {c.high:,g} | {c.source} | {'pass' if c.passed else '**FAIL**'} |"
        )
    for workbook, sheets in counts.items():
        lines += [
            "",
            f"## {workbook}",
            "",
            "| Sheet | Rows |",
            "|---|---|",
            *(f"| {k} | {v:,} |" for k, v in sheets.items()),
        ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
