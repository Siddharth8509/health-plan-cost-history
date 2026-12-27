"""Rules of law and common sense that no row may break. Each function counts what breaks its rule, so 0 is good.

They read the finished tables and calculate everything themselves. From the generator they take only the types of what
they read, never a function or a list. Otherwise a mistake over there would hide itself here.
"""

from __future__ import annotations

import calendar
import statistics
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from src.utils.settings import BUSINESS_TIME_ZONE
from tools.data_generator.plans import Plan
from tools.data_generator.simulation import World
from tools.data_generator.store import Row

# These figures, and small formulas like age_on(), exist in the generator as well. The copies are on purpose: whoever
# changes one has to do it in both places, and until then the checks say no. So don't import them from there.

# Dollars an hour, by state and year.
MINIMUM_WAGE = {
    "AZ": {2025: 14.70, 2026: 15.15, 2027: 15.65},
    "GA": {2025: 7.25, 2026: 7.25, 2027: 7.25},
    "OH": {2025: 10.70, 2026: 11.00, 2027: 11.40},
    "TX": {2025: 7.25, 2026: 7.25, 2027: 7.25},
}
WEEKLY_HOURS = {"FULL_TIME": 40, "PART_TIME": 20}
# From how many full-time employees a company can be fined. Part-time staff count along: 120 hours a month are one employee.
LARGE_EMPLOYER, HOURS_FOR_ONE = 50, 120
# What people who smoke pay, in percent of the normal price, by insurer. The law allows up to 150.
TOBACCO_PERCENT = {
    "00101": 105, "00114": 120, "00127": 110, "00133": 115, "00148": 115,
    "00152": 110, "00166": 105, "00179": 120, "00185": 100, "00198": 115,
}  # fmt: skip
# The most one person can have to pay in a year.
LEGAL_MAXIMUM = {2026: 10_600, 2027: 12_000}
# A plan that goes with a health savings account: lowest deductible, highest yearly maximum. Bronze and catastrophic
# plans always count as one.
HSA_LIMITS = {2026: (1_700, 8_500), 2027: (1_750, 8_700)}
ALWAYS_HSA = {"bronze", "expanded_bronze", "catastrophic"}
# The federal age curve at a few ages: the price compared with that of somebody of 21.
AGE_CURVE = {0: 0.765, 14: 0.765, 18: 0.913, 30: 1.135, 40: 1.278, 50: 1.786, 60: 2.714, 64: 3.0, 65: 3.0}
# Trades in which a company can be called "Smith & Sons": builders, plumbers, electricians, truckers, garages,
# machine shops, landscapers and suppliers.
FAMILY_TRADES = {"236220", "238220", "238210", "484121", "811111", "332710", "561730", "423840"}
# The clock on the wall, by state. Arizona has no summer time.
CLOCKS = {
    "AZ": "America/Phoenix",
    "GA": "America/New_York",
    "OH": "America/New_York",
    "TX": "America/Chicago",
}

IN_PROGRESS = (
    "READY_TO_APPLY",
    "AWAITING_MEDICAL",
    "AWAITING_EMPLOYEE",
    "CARRIER_APPLICATION_SENT",
    "AWAITING_PAYMENT",
)


def day(text: str) -> date:
    return date.fromisoformat(text)


def age_on(born: date, when: date) -> int:
    """Both days as a number like 20270104. Every 10,000 between them is a birthday."""
    return (int(f"{when:%Y%m%d}") - int(f"{born:%Y%m%d}")) // 10_000


def us_day(moment: datetime) -> date:
    """The day where the employers are, as in the reports. In the evening it is tomorrow already in UTC."""
    return moment.astimezone(ZoneInfo(BUSINESS_TIME_ZONE)).date()


def us_midnight(when: date) -> datetime:
    return datetime.combine(when, time(), ZoneInfo(BUSINESS_TIME_ZONE))


def end_of_month(when: date) -> date:
    return when.replace(day=calendar.monthrange(when.year, when.month)[1])


def could_be_a_real_npi(npi: int) -> bool:
    """The last digit of a doctor's number follows from the others (Luhn). 24 stands for the prefix 80840."""
    from_the_right = [int(d) for d in reversed(str(npi))]
    doubled = sum(sum(divmod(2 * d, 10)) for d in from_the_right[1::2])
    return (24 + doubled + sum(from_the_right[::2])) % 10 == 0


@dataclass(frozen=True)
class Coverage:
    """A medical plan somebody submitted, and the days on which it is in force. An end before the start: cancelled."""

    period: Row
    benefit: Row
    start: date
    end: date

    @property
    def is_in_force(self) -> bool:
        return self.end >= self.start


def coverages(world: World) -> list[Coverage]:
    periods = world.store.current["onboarding_period"]
    found = []
    for b in world.store.current["benefit"].values():
        if b["benefit_type"] == "MAJOR_MEDICAL" and b["status"] != "IN_CART":
            p = periods[(b["period_id"],)]
            found.append(Coverage(p, b, day(p["effective_from"]), day(p["effective_until"])))
    return found


def members(world: World) -> dict[str, list[Row]]:
    """Who each plan covers, by benefit."""
    insured = world.store.current["insured"]
    found: dict[str, list[Row]] = defaultdict(list)
    for link in world.store.current["benefit_to_insured"].values():
        found[link["benefit_id"]].append(insured[(link["insured_id"],)])
    return found


def households(world: World) -> dict[str, list[Row]]:
    """Everybody in the household of an employee, by enrollment."""
    found: dict[str, list[Row]] = defaultdict(list)
    for person in world.store.current["insured"].values():
        found[person["period_id"]].append(person)
    return found


# ------------------------------------------------------------------ coverage
def two_plans_on_one_day(world: World) -> int:
    by_employee: dict[str, list[Coverage]] = defaultdict(list)
    for c in coverages(world):
        if c.is_in_force:
            by_employee[c.period["employee_id"]].append(c)
    return sum(
        any(a is not b and a.start <= b.end and b.start <= a.end for a in own for b in own)
        for own in by_employee.values()
    )


def covered_after_leaving(world: World) -> int:
    """Coverage may run to the end of the month in which somebody left."""
    employees = world.store.current["employee"]
    left = {
        k[0]: end_of_month(day(e["termination_date"])) for k, e in employees.items() if e["termination_date"]
    }
    return sum(
        c.is_in_force and c.end > left.get(c.period["employee_id"], date.max) for c in coverages(world)
    )


def eligible_after_leaving(world: World) -> int:
    """Somebody who left before the first eligible day was never eligible."""
    return sum(
        day(e["termination_date"]) < day(e["eligible_from"]) <= day(e["eligible_until"])
        for e in world.store.current["employee"].values()
        if e["termination_date"]
    )


def still_in_progress_for_leavers(world: World) -> int:
    employees = world.store.current["employee"]
    return sum(
        b["status"] in IN_PROGRESS and employees[(b["employee_id"],)]["termination_date"] is not None
        for b in world.store.current["benefit"].values()
    )


def started_before_the_choice(world: World) -> int:
    return sum(c.is_in_force and us_day(c.benefit["submitted_at"]) >= c.start for c in coverages(world))


def chosen_after_the_deadline(world: World) -> int:
    return sum(
        us_day(c.benefit["submitted_at"]) > day(c.period["onboarding_until"]) for c in coverages(world)
    )


def opened_after_the_start(world: World) -> int:
    return sum(
        p["onboarding_from"] >= p["effective_from"] for p in world.store.current["onboarding_period"].values()
    )


def children_covered_too_long(world: World) -> int:
    """A child is covered up to the end of the month of the 26th birthday."""
    end_date, covered = world.settings.end_date, members(world)
    broken = 0
    for c in (c for c in coverages(world) if c.is_in_force):
        last_known = min(
            c.end, max(c.start, end_date)
        )  # what comes after the end of the data hasn't happened yet
        month_before = last_known.replace(day=1) - timedelta(days=1)
        broken += sum(
            m["type"] == "CHILD_OR_OTHER_DEPENDENT" and age_on(day(m["date_of_birth"]), month_before) >= 26
            for m in covered[c.benefit["id"]]
        )
    return broken


# ------------------------------------------------------------------ what a plan costs
def price_of(plan: Plan, area: str, people: list[Row], start: date) -> float:
    """45 CFR 147.102: everybody has a price of their own, but of the children under 21 only the three oldest pay.

    The tobacco price isn't rounded here, so each person who smokes can make a difference of half a cent.
    """
    paying, children = [], []
    for person in people:
        is_child = person["type"] == "CHILD_OR_OTHER_DEPENDENT"
        age = age_on(day(person["date_of_birth"]), start)
        price = float(plan.prices[area][min(age, 65)])
        if person["is_smoker"] and age >= 21:
            price *= TOBACCO_PERCENT[plan.carrier.issuer_id] / 100
        (children if is_child and age < 21 else paying).append((person["date_of_birth"], price))
    return sum(price for _, price in paying) + sum(price for _, price in sorted(children)[:3])


def wrong_premiums(world: World) -> int:
    plans = {(p.plan_id, p.year): p for group in world.feed.plans.values() for p in group}
    area = {
        i["period_id"]: i["rating_area"]
        for i in world.store.current["insured"].values()
        if i["type"] == "EMPLOYEE"
    }
    covered, broken = members(world), 0
    for b in world.store.current["benefit"].values():
        if b["benefit_type"] == "MAJOR_MEDICAL" and b["external_plan_id"]:
            start = day(world.store.current["onboarding_period"][(b["period_id"],)]["effective_from"])
            plan = plans[b["external_plan_id"], start.year]
            people = covered[b["id"]]
            rounding = 0.001 + 0.005 * sum(bool(person["is_smoker"]) for person in people)
            broken += abs(price_of(plan, area[b["period_id"]], people, start) - b["premium"]) > rounding
    return broken


# ------------------------------------------------------------------ reasons to say no
def _age(period: Row, person: Row) -> int:
    return age_on(day(person["date_of_birth"]), day(period["effective_from"]))


def _waived(world: World, reason: str) -> Iterator[tuple[Row, list[Row]]]:
    """Every "no" with this reason, with the household. The employee comes first."""
    homes = households(world)
    for p in world.store.current["onboarding_period"].values():
        if p["is_waived"] and p["waived_reason"] == reason:
            yield p, sorted(homes[p["id"]], key=lambda i: i["type"] != "EMPLOYEE")


def parents_plan_too_old(world: World) -> int:
    return sum(_age(p, home[0]) >= 26 for p, home in _waived(world, "Covered by a parent's plan"))


def spouses_plan_without_spouse(world: World) -> int:
    return sum(
        all(i["subtype"] != "SPOUSE" for i in home)
        for _, home in _waived(world, "Covered by a spouse's plan")
    )


def medicare_too_young(world: World) -> int:
    return sum(_age(p, home[0]) < 65 for p, home in _waived(world, "Has Medicare"))


def says_no_because_of_medicare(world: World) -> float:
    """Of the employees of 65 and older who answered: the share who said no because they have Medicare."""
    periods, chosen = world.store.current["onboarding_period"], {c.period["id"] for c in coverages(world)}
    old = [
        periods[(i["period_id"],)]
        for i in world.store.current["insured"].values()
        if i["type"] == "EMPLOYEE" and _age(periods[(i["period_id"],)], i) >= 65
    ]
    no = sum(p["waived_reason"] == "Has Medicare" for p in old)
    return no / max(1, no + sum(p["id"] in chosen for p in old))


def old_partners_on_the_plan(world: World) -> float:
    """Of the partners of 65 and older in a household with a plan: the share who is on it, and not on Medicare."""
    homes, covered = households(world), members(world)
    found = [
        any(i is m for m in covered[c.benefit["id"]])
        for c in coverages(world)
        for i in homes[c.period["id"]]
        if i["type"] == "SPOUSE_OR_DOMESTIC_PARTNER" and _age(c.period, i) >= 65
        if c.benefit["plan_policy_type"] == "IFP"
    ]
    return sum(found) / max(1, len(found))


# ------------------------------------------------------------------ when people do things, and how far they are
def decisions(world: World) -> list[tuple[datetime, Row]]:
    """Every choice and every "no" that a person made, with the enrollment."""
    periods = world.store.current["onboarding_period"]
    chosen = [
        (b["submitted_at"], periods[(b["period_id"],)])
        for b in world.store.current["benefit"].values()
        if b["benefit_type"] == "MAJOR_MEDICAL" and b["submitted_at"] and b["submission_type"] != "AUTOMATIC"
    ]
    return chosen + [(p["waived_at"], p) for p in periods.values() if p["is_waived"]]


def logins(world: World) -> list[tuple[datetime, Row]]:
    periods = world.store.current["onboarding_period"]
    return [
        (c.values["last_user_login"], periods[c.key])
        for c in world.store.changes
        if c.table == "onboarding_period" and "last_user_login" in c.values
    ]


def decided_without_looking(world: World) -> int:
    """People who chose a plan or said no themselves, but hadn't opened the application in the hours before."""
    periods = world.store.current["onboarding_period"]
    decided = [(p["waived_at"], p) for p in periods.values() if p["is_waived"]]
    decided += [
        (b["submitted_at"], periods[(b["period_id"],)])
        for b in world.store.current["benefit"].values()
        if b["submission_type"] == "BY_EMPLOYEE"
    ]
    broken = 0
    for moment, period in decided:
        login = period["last_user_login"]
        broken += login is None or not timedelta(0) < moment - login < timedelta(hours=4)
    return broken


def _on_the_wall(world: World, moments: list[tuple[datetime, Row]]) -> list[datetime]:
    """The same moments as the clock showed them where that person lives."""
    employees = world.store.current["employee"]
    return [m.astimezone(ZoneInfo(CLOCKS[employees[(p["employee_id"],)]["state"]])) for m, p in moments]


def at_the_weekend(world: World, moments: list[tuple[datetime, Row]]) -> float:
    return sum(m.weekday() >= 5 for m in _on_the_wall(world, moments)) / max(1, len(moments))


def at_night(world: World, moments: list[tuple[datetime, Row]]) -> float:
    """Between 11 in the evening and 6 in the morning."""
    return sum(m.hour >= 23 or m.hour < 6 for m in _on_the_wall(world, moments)) / max(1, len(moments))


def in_the_last_three_days(world: World) -> float:
    """Of the decisions in the yearly windows: the share on the last day or the two before it."""
    left = [
        (day(p["onboarding_until"]) - us_day(moment)).days
        for moment, p in decisions(world)
        if not p["is_special_enrollment"]
    ]
    return sum(days < 3 for days in left) / max(1, len(left))


def without_an_answer(world: World) -> tuple[list[Row], list[Row]]:
    """Enrollments without a choice or a "no": those with an open window, and those who missed the deadline."""
    now, last = world.store.current, str(world.settings.end_date)
    answered = {b["period_id"] for b in now["benefit"].values() if b["status"] != "IN_CART"}
    silent = [p for p in now["onboarding_period"].values() if not p["is_waived"] and p["id"] not in answered]
    missed = [p for p in silent if not p["is_active"] and p["onboarding_until"] < last]
    return [p for p in silent if p["is_active"] and p["onboarding_until"] >= last], missed


def have_logged_in(periods: list[Row]) -> float:
    return sum(p["last_user_login"] is not None for p in periods) / max(1, len(periods))


def have_saved_something(world: World, periods: list[Row]) -> float:
    """A plan in the cart, or an answer about risk, doctors or medicines."""
    now = world.store.current
    saved = {b["period_id"] for b in now["benefit"].values()}
    for table in ("shopping_preference", "provider_preference", "drug_preference"):
        saved |= {row["onboarding_period_id"] for row in now[table].values()}
    return sum(p["id"] in saved for p in periods) / max(1, len(periods))


# ------------------------------------------------------------------ work and pay
def underpaid(world: World) -> int:
    """Employees who earned less than the minimum wage of their state and year at any moment of the history."""
    store = world.store
    rows = {row["id"]: dict(row) for _, row in store.created["employee"]}
    moments = [(us_day(moment).year, row["id"], {}) for moment, row in store.created["employee"]]
    moments += [
        (us_day(c.at).year, c.key[0], c.values)
        for c in store.changes
        if c.table == "employee" and c.op == "U"
    ]
    # Nothing has to change in the row when a new year brings a higher minimum, so look at how it ended as well.
    last = str(world.settings.end_date)
    moments += [
        (int((e["termination_date"] or last)[:4]), e["id"], {}) for e in store.current["employee"].values()
    ]
    broken = set()
    for year, key, values in moments:
        row = rows[key]
        row.update(values)
        if row["salary"] < MINIMUM_WAGE[row["state"]][year] * 52 * WEEKLY_HOURS[row["employment_type"]]:
            broken.add(key)
    return len(broken)


def hired_too_young(world: World) -> int:
    return sum(
        age_on(day(e["date_of_birth"]), day(e["hire_date"])) < 18
        for e in world.store.current["employee"].values()
    )


def hired_before_the_company(world: World) -> int:
    founded = {
        r["id"]: us_day(r["created_at"]) - timedelta(days=round(r["years_in_business"] * 365.25))
        for r in world.store.current["employer"].values()
    }
    return sum(
        day(e["hire_date"]) < founded[e["employer_id"]] for e in world.store.current["employee"].values()
    )


def waited_too_long(world: World) -> int:
    """26 CFR 54.9815-2708: nobody waits more than 90 days, unless the employer itself starts later."""
    starts: dict[str, str] = {}
    for p in world.store.current["open_enrollment_period"].values():
        starts[p["employer_id"]] = min(p["effective_from"], starts.get(p["employer_id"], "9999"))
    return sum(
        day(e["eligible_from"]) > max(day(starts[e["employer_id"]]), day(e["hire_date"]) + timedelta(days=90))
        for e in world.store.current["employee"].values()
    )


def hours_a_year(row: Row) -> int:
    """How the law counts somebody: a full-time employee is one, however long the week is. Others count by their hours."""
    if row["employment_type"] == "FULL_TIME":
        return HOURS_FOR_ONE * 12
    return WEEKLY_HOURS["PART_TIME"] * 52


def wrong_large_employer_marks(world: World) -> int:
    """26 CFR 54.4980H-2: 50 full-time employees or more, on average over the months of the year before.

    The application counts every December for the year to come. A company whose staff was entered after that has no
    months to look back on, so the day on which it was entered decides. Without staff nobody knows.
    """
    store, end = world.store, world.settings.end_date
    year = end.year if end >= date(end.year, 12, 2) else end.year - 1
    changes = defaultdict(list)
    for c in store.changes:
        if c.table == "employee":
            changes[c.key[0]].append(c)
    entered: dict[str, date] = {}
    at_first: Counter[str] = Counter()
    by_month: dict[str, Counter[int]] = defaultdict(Counter)
    for moment, version in store.created["employee"]:
        if (version["id"],) not in store.current["employee"]:
            continue  # entered twice by mistake
        company, row, coming = version["employer_id"], dict(version), iter(changes[version["id"]])
        if entered.setdefault(company, us_day(moment)) == us_day(moment):
            at_first[company] += hours_a_year(row)
        change = next(coming, None)
        for month in range(1, 13):
            first = date(year, month, 1)
            while change and change.at < us_midnight(first):
                row.update(change.values)
                change = next(coming, None)
            if moment < us_midnight(first) and (row["termination_date"] or "9999") >= str(first):
                by_month[company][month] += hours_a_year(row)
    enough = LARGE_EMPLOYER * HOURS_FOR_ONE * 12
    expected = {
        company: sum(months.values()) >= enough * len(months)
        if (months := by_month.get(company))
        else at_first[company] >= enough
        for company in entered
    }
    return sum(
        e["is_applicable_large_employer"] != expected.get(e["id"]) for e in store.current["employer"].values()
    )


def big_changes_in_pay(world: World) -> list[tuple[Row, Row]]:
    """Every change by more than a yearly raise brings: a promotion, or other hours. The row before and after it."""
    rows = {row["id"]: row for _, row in world.store.created["employee"]}
    found = []
    for c in world.store.changes:
        if c.table == "employee" and c.op == "U":
            before = rows[c.key[0]]
            rows[c.key[0]] = after = {**before, **c.values}
            if abs(after["salary"] / before["salary"] - 1) > 0.075:
                found.append((before, after))
    return found


def went_up(world: World) -> float:
    """Of the big changes in pay of full-time staff with a salary: the share who got more."""
    ups = [
        after["salary"] > before["salary"]
        for before, after in big_changes_in_pay(world)
        if (before["employment_type"], before["wage_type"]) == ("FULL_TIME", "SALARY")
    ]
    return sum(ups) / max(1, len(ups))


def raise_of_a_promotion(world: World) -> float:
    """What a better job brings to somebody who works full-time and keeps doing so: the median."""
    raises = [
        after["salary"] / before["salary"] - 1
        for before, after in big_changes_in_pay(world)
        if before["employment_type"] == after["employment_type"] == "FULL_TIME"
        and after["salary"] > before["salary"]
    ]
    return statistics.median(raises) if raises else 0.0


def piled_up(ages: list[int]) -> float:
    """The most people of one age, compared with the ages before and after it. Somebody of 80 who is made 68 to fit
    into a range ends up in such a pile. Ages with fewer than 30 people say nothing."""
    count = Counter(ages)
    return max(
        (2 * n / max(1, count[age - 1] + count[age + 1]) for age, n in count.items() if n >= 30), default=1.0
    )


def pile_of_one_age(world: World) -> float:
    """As old as they were when they were entered, because that is when somebody chose the age."""

    def ages(table: str) -> list[int]:
        return [
            age_on(day(row["date_of_birth"]), us_day(moment))
            for moment, row in world.store.created[table]
            if row.get("sub_type") != "CHILD"
        ]

    return max(piled_up(ages("employee")), piled_up(ages("dependent")))


def on_a_weekend(world: World, column: str) -> float:
    days = [day(e[column]) for e in world.store.current["employee"].values() if e[column]]
    return sum(d.weekday() >= 5 for d in days) / max(1, len(days))


def busiest_hiring_day(world: World) -> float:
    """Share of employees hired on the most common day of the year. Around 1 in 365 is normal."""
    days = Counter(e["hire_date"][5:] for e in world.store.current["employee"].values())
    return max(days.values()) / sum(days.values())


# ------------------------------------------------------------------ people, companies and plans
def outside_their_class(world: World) -> int:
    """Employees whose work, address or label isn't what the employer wrote down for their class."""
    now = world.store.current
    years = {d["id"]: d["year"] for d in now["class_definition"].values()}
    newest: dict[tuple[str, str], Row] = {}
    for item in sorted(now["class_definition_item"].values(), key=lambda i: years[i["class_definition_id"]]):
        newest[item["employer_id"], item["class_name"]] = item
    conditions = ("employment_type", "wage_type", "state", "rating_area", "custom_class_category")
    return sum(
        (item := newest.get((e["employer_id"], e["class"]))) is None
        or any(item[c] not in (None, e[c]) for c in conditions)
        for e in now["employee"].values()
    )


def impossible_pregnancies(world: World) -> int:
    end = world.settings.end_date
    return sum(
        r["is_pregnant"]
        and not (r["gender"] == "FEMALE" and 16 <= age_on(day(r["date_of_birth"]), end) <= 50)
        for table in ("employee", "dependent", "insured")
        for r in world.store.current[table].values()
    )


def odd_company_names(world: World) -> int:
    """Two companies with one name, "Smith & Sons" for a church, or a town stuck behind a name."""
    rows = list(world.store.current["employer"].values())
    count = Counter(r["name"] for r in rows)
    return sum(
        count[r["name"]] > 1
        or " of " in r["name"]
        or ("& Sons" in r["name"] and r["naics_code"] not in FAMILY_TRADES)
        for r in rows
    )


def wrong_hsa_flags(plans: list[Plan]) -> int:
    """Every bronze and catastrophic plan goes with a health savings account, others only within the legal limits."""
    broken = 0
    for p in plans:
        lowest_deductible, highest_maximum = HSA_LIMITS[p.year]
        if p.metal in ALWAYS_HSA:
            broken += not p.is_hsa
        else:
            broken += p.is_hsa and not (
                p.deductible >= lowest_deductible and p.out_of_pocket_max <= highest_maximum
            )
    return broken


def above_the_legal_maximum(plans: list[Plan]) -> int:
    return sum(p.out_of_pocket_max > LEGAL_MAXIMUM[p.year] for p in plans)


def distance_from_the_age_curve(plans: list[Plan]) -> float:
    return max(
        abs(prices[age] / prices[21] - expected)
        for p in plans
        for prices in p.prices.values()
        for age, expected in AGE_CURVE.items()
    )


# ------------------------------------------------------------------ shares
def without_allowance(world: World) -> float:
    """Share of employees in a class for which their employer pays nothing."""
    paid = {(i["employer_id"], i["class"]) for i in world.store.current["allowance_model_item"].values()}
    employees = world.store.current["employee"].values()
    return sum((e["employer_id"], e["class"]) not in paid for e in employees) / len(employees)
