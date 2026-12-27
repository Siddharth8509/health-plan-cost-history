"""The data generator, on a tiny invented map: no downloads, a few seconds."""

import ast
import dataclasses
import json
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from src.sources.hr.tables import PRIMARY_KEYS
from tools.data_generator import enrollment, people, plans, profile, reference_lists, rules
from tools.data_generator.employees import Employees
from tools.data_generator.enrollment import household_premium, invalid_npi
from tools.data_generator.geography import Geography, Place
from tools.data_generator.people import Person
from tools.data_generator.reference_lists import lowest_pay
from tools.data_generator.settings import MARITAL_STATUS_ADDED, Random, Settings, at
from tools.data_generator.simulation import simulate
from tools.data_generator.store import Store

SETTINGS = Settings(3, date(2026, 12, 15), ("AZ", "TX"), 8, 24, 6, 80)
# Enough people for the rare things: somebody who leaves before the first eligible day, a child who turns 26.
MANY = Settings(5, date(2026, 12, 15), ("AZ", "TX"), 8, 24, 20, 900)


def small_map() -> Geography:
    places = []
    for state, first_zip, fips in (("AZ", 85001, "0401"), ("TX", 75001, "4801")):
        for i in range(8):
            county = i // 2
            places.append(
                Place(state, str(first_zip + i), f"{fips}{county}", f"County {county}", f"{state}-{county % 3 + 1:02d}",
                      "Town", 33 + i / 10, -112 + i / 10, 1000.0 * (i + 1))
            )  # fmt: skip
    return Geography(places)


@pytest.fixture(scope="module")
def world():
    return simulate(SETTINGS, small_map())


@pytest.fixture(scope="module")
def busy():
    return simulate(MANY, small_map())


@pytest.fixture(scope="module")
def draft():
    """The same as `busy`, for tests that change something."""
    return simulate(MANY, small_map())


def test_every_profile_check_passes(world):
    assert [c for c in profile.checks(world) if not c.passed] == []


def test_no_rule_is_broken_among_many_people(busy):
    assert [c for c in profile.rule_checks(busy) if not c.passed] == []


def test_same_seed_same_data(world):
    again = simulate(SETTINGS, small_map())
    assert again.store.created == world.store.created
    assert again.store.changes == world.store.changes


def test_replaying_the_changes_gives_the_final_state(world):
    """The workbook holds first versions and changes. Together they must explain how things ended."""
    store = world.store
    for table, rows in store.created.items():
        state = {tuple(row[k] for k in PRIMARY_KEYS[table]): dict(row) for _, row in rows}
        for change in (c for c in store.changes if c.table == table):
            if change.op == "D":
                del state[change.key]
            else:
                state[change.key].update(change.values)
        assert state == store.current[table], table


def test_nothing_changes_before_it_exists(world):
    created = {
        (table, tuple(row[k] for k in PRIMARY_KEYS[table])): moment
        for table, rows in world.store.created.items()
        for moment, row in rows
    }
    assert all(created[c.table, c.key] < c.at for c in world.store.changes)


def test_marital_status_starts_in_september(world):
    first = [row for moment, row in world.store.created["employee"] if moment < at(MARITAL_STATUS_ADDED)]
    assert first
    assert all(row["marital_status"] is None for row in first)


def test_members_pay_what_the_allowance_does_not(world):
    medical = [b for b in world.store.current["benefit"].values() if b["benefit_type"] == "MAJOR_MEDICAL"]
    assert medical
    for b in medical:
        assert b["employee_monthly_contribution"] + b["employer_monthly_contribution"] == pytest.approx(
            b["premium"]
        )


def test_the_chosen_plan_is_sold_where_the_person_lives(world):
    home = {(i["period_id"]): i for i in world.store.current["insured"].values() if i["type"] == "EMPLOYEE"}
    plans = {(p.plan_id, p.year): p for group in world.feed.plans.values() for p in group}
    for b in world.store.current["benefit"].values():
        if b["external_plan_id"]:
            year = int(world.store.current["onboarding_period"][(b["period_id"],)]["effective_from"][:4])
            assert home[b["period_id"]]["rating_area"] in plans[b["external_plan_id"], year].areas


def test_vendor_files_agree_with_each_other(world):
    files = world.feed.files("AZ", 2026)
    plans = {p["id"] for p in files["plans"]}
    areas = {a["id"] for a in files["rating_areas"]}
    unknown = {p["plan_id"] for p in files["pricings"]} - plans
    assert unknown
    assert all(plan_id.endswith("9990001") for plan_id in unknown)  # the deliberate vendor mistakes
    assert {p["rating_area_id"] for p in files["pricings"]} <= areas
    assert {p["service_area_id"] for p in files["plans"]} <= {s["id"] for s in files["service_areas"]}
    prices = defaultdict(int)
    for p in files["pricings"]:
        prices[p["plan_id"], p["rating_area_id"]] += 1
    assert max(prices.values()) == 1


def test_details_are_valid_json(world):
    texts = [r["metadata"] for r in world.store.current["enrollment_activity_log"].values() if r["metadata"]]
    assert texts
    assert all(isinstance(json.loads(t), dict) for t in texts)


@pytest.mark.parametrize("first_nine", [100000000, 123456789, 199999999])
def test_provider_numbers_are_never_real(first_nine):
    assert not rules.could_be_a_real_npi(invalid_npi(first_nine))


def test_a_known_real_style_number_is_recognised():
    assert rules.could_be_a_real_npi(1234567893)  # the example number from the official specification


# ------------------------------------------------------------------ what a household pays
def member(born: date, role: str = "EMPLOYEE", smokes: bool = False) -> Person:
    return Person("A", "B", "MALE", born, "666-00-0000", smokes, "US_CITIZEN", "MODERATE", role)


# One plan that costs as many dollars as somebody is old, and twice that for people who smoke.
PRICES = np.array([[float(age) for age in range(66)]])
START = date(2027, 1, 1)


@pytest.mark.parametrize(
    ("household", "expected"),
    [
        pytest.param([member(date(1987, 1, 1))], 40, id="one adult"),
        pytest.param([member(date(1987, 1, 1), smokes=True)], 80, id="an adult who smokes"),
        pytest.param([member(date(2007, 1, 1), smokes=True)], 20, id="nobody pays for smoking before 21"),
        pytest.param([member(date(2006, 1, 1), smokes=True)], 42, id="from the 21st birthday they do"),
        pytest.param([member(date(1957, 1, 1))], 65, id="one price from 65 on"),
        pytest.param(  # 40 + 20 + 18 + 10; the child of 5 is free
            [member(date(1987, 1, 1)), *(member(date(2027 - a, 1, 1), "CHILD") for a in (5, 18, 20, 10))],
            88,
            id="the three oldest children pay",
        ),
        pytest.param(  # 40 + 22 + 20 + 18 + 10: a child of 21 pays as an adult, next to three others
            [member(date(1987, 1, 1)), *(member(date(2027 - a, 1, 1), "CHILD") for a in (22, 5, 18, 20, 10))],
            110,
            id="children from 21 on always pay",
        ),
        pytest.param(  # 20 + 19 + 3 + 2 + 1: the parents are no children, whatever their age
            [
                member(date(2007, 1, 1)),
                member(date(2008, 1, 1), "SPOUSE"),
                *(member(date(2027 - a, 1, 1), "CHILD") for a in (0, 1, 2, 3)),
            ],
            45,
            id="parents under 21 always pay",
        ),
    ],
)
def test_what_a_household_pays(household, expected):
    assert household_premium(PRICES, PRICES * 2, household, START).tolist() == [expected]


def test_people_who_smoke_pay_the_price_in_the_vendor_file(busy):
    """The application and the vendor's file must show the same dollars, or no report could compare them."""
    rows = {
        (r["plan_id"], year, r["rating_area_id"]): r
        for year in (2026, 2027)
        for state in ("AZ", "TX")
        for r in busy.feed.files(state, year)["pricings"]
    }
    covered, checked = rules.members(busy), 0
    for c in rules.coverages(busy):
        people = covered[c.benefit["id"]]
        if len(people) == 1 and people[0]["is_smoker"] and c.benefit["external_plan_id"]:
            age = min(65, rules._age(c.period, people[0]))
            area = people[0]["rating_area"].replace("-", "")
            assert (
                c.benefit["premium"]
                == rows[c.benefit["external_plan_id"], c.start.year, area][f"age_{age}_tobacco"]
            )
            checked += 1
    assert checked > 5


# ------------------------------------------------------------------ the course of an enrollment
def test_a_new_plan_ends_the_old_one_the_day_before(busy):
    """Also in the records: the old plan has its last day from the moment the new one is chosen."""
    by_employee = defaultdict(list)
    for c in rules.coverages(busy):
        if c.is_in_force and c.start.year == 2026:
            by_employee[c.period["employee_id"]].append(c)
    changed = [sorted(own, key=lambda c: c.start) for own in by_employee.values() if len(own) > 1]
    assert changed
    # Only two things explain days without a plan in between: being away, or saying no for a while.
    away = {h["employee_id"] for h in busy.store.current["eligibility_history"].values()}
    said_no = {
        (p["employee_id"], date.fromisoformat(p["effective_from"]))
        for p in busy.store.current["onboarding_period"].values()
        if p["is_waived"]
    }
    for own in changed:
        person = own[0].period["employee_id"]
        for old, new in pairwise(own):
            assert old.benefit["status"] == "ENDED"
            next_day = old.end + timedelta(days=1)
            assert new.start == next_day or person in away or (person, next_day) in said_no


def test_somebody_who_leaves_early_was_never_eligible_and_the_enrollment_is_cancelled(busy):
    employees = busy.store.current["employee"]
    early = {
        k[0]
        for k, e in employees.items()
        if e["termination_date"] and e["termination_date"] < e["eligible_from"]
    }
    assert early
    applications = {a["benefit_id"]: a for a in busy.store.current["carrier_application"].values()}
    cancelled = [c for c in rules.coverages(busy) if c.period["employee_id"] in early and not c.is_in_force]
    assert cancelled
    for c in cancelled:
        assert (c.start - c.end).days == 1
        assert c.benefit["status"] == "ENDED"
        assert not c.period["is_active"]
        if c.benefit["id"] in applications:
            assert applications[c.benefit["id"]]["status"] == "CANCELLED"


def nobody_decided_yet(world):
    return next(
        e
        for worker in world.employees.all
        for e in worker.enrollments
        if worker.left is None and not e.benefits and not e.row["is_waived"] and e.effective.year == 2027
    )


def test_leaving_stops_an_application_that_is_not_confirmed_yet():
    """Nobody works on it any more, so it must not wait for the end of the month to be cancelled."""
    world = simulate(SETTINGS, small_map())
    enrollments, waiting = world.enrollments, nobody_decided_yet(world)
    world.store.update("onboarding_period", waiting.row, is_active=True)
    alone = waiting.insured[:1]
    chosen = [enrollments._add_benefit(waiting, *enrollments._pick_plan(waiting, alone), alone)]
    enrollments._submit(waiting, chosen, "BY_EMPLOYEE")
    enrollments._send_application(waiting, chosen, waiting.worker.employer.agents[0])
    enrollments.stop(waiting.worker, date(2027, 12, 31))
    assert (waiting.effective - waiting.until).days == 1
    assert [b["status"] for b in waiting.benefits] == ["ENDED"]
    assert [a["status"] for a in waiting.applications] == ["CANCELLED"]


def test_a_child_leaves_the_plan_after_the_month_of_the_26th_birthday(busy):
    events = [
        e
        for e in busy.store.current["qualifying_life_event"].values()
        if e["other_reason"] == "Child turned 26"
    ]
    assert events
    covered = rules.members(busy)
    plans = {c.period["id"]: c for c in rules.coverages(busy)}
    for event in events:
        new = plans[event["onboarding_period_id"]]
        old = max(
            (
                c
                for c in plans.values()
                if c.period["employee_id"] == event["employee_id"] and c.start < new.start
            ),
            key=lambda c: c.start,
        )
        gone = {m["dependent_id"] for m in covered[old.benefit["id"]]} - {
            m["dependent_id"] for m in covered[new.benefit["id"]]
        }
        birthdays = [m["date_of_birth"] for m in covered[old.benefit["id"]] if m["dependent_id"] in gone]
        assert birthdays
        assert all(int(b[5:7]) == old.end.month and old.end.year - int(b[:4]) == 26 for b in birthdays)
        assert new.benefit["external_plan_id"] == old.benefit["external_plan_id"]


def test_classes_without_an_allowance_get_no_invitation(busy):
    paid = {(i["employer_id"], i["class"]) for i in busy.store.current["allowance_model_item"].values()}
    classes = {(e["employer_id"], e["class"]) for e in busy.store.current["employee"].values()}
    assert classes - paid
    invited = {(p["employer_id"], p["class"]) for p in busy.store.current["onboarding_period"].values()}
    assert invited <= paid


# ------------------------------------------------------------------ when people do things
def test_people_decide_on_working_days_and_not_at_night(busy):
    """Two of seven days are weekend, so without a preference it would be 0.29."""
    for moments in (rules.decisions(busy), rules.logins(busy)):
        assert len(moments) > 500
        assert 0.06 < rules.at_the_weekend(busy, moments) < 0.18
        assert rules.at_night(busy, moments) < 0.04


def test_many_decide_in_the_last_days(busy):
    assert 0.2 < rules.in_the_last_three_days(busy) < 0.55


@pytest.mark.parametrize(
    ("state", "day", "hours_to_utc"),
    [("AZ", date(2026, 7, 7), 7), ("TX", date(2026, 7, 7), 5), ("OH", date(2026, 7, 7), 4), ("OH", date(2026, 12, 8), 5)],
)  # fmt: skip
def test_the_hour_of_the_day_is_that_of_the_state(state, day, hours_to_utc):
    """Evenings are evenings: at the same hour on the wall it is later in UTC for somebody in Arizona."""
    rng = Random(1)
    local = [rng.personal_time(day, state) - timedelta(hours=hours_to_utc) for _ in range(4_000)]
    assert {m.date() for m in local} == {day}
    assert min(m.hour for m in local) >= 6
    evening = sum(17 <= m.hour < 23 for m in local) / 4_000
    lunch = sum(11 <= m.hour < 14 for m in local) / 4_000
    assert evening > 0.35
    assert lunch > 0.25


def test_the_first_look_comes_early_and_the_decision_late():
    """A window of 28 days from a Monday to a Sunday. Eight of the days are at a weekend, that is 0.29."""
    rng, first, last = Random(1), date(2026, 8, 3), date(2026, 8, 30)
    looks = [rng.day_in_window(first, last, late=False) for _ in range(2_000)]
    decisions = [rng.day_in_window(first, last, late=True) for _ in range(2_000)]
    assert {*looks, *decisions} <= {first + timedelta(days=n) for n in range(28)}
    assert sum(d < date(2026, 8, 17) for d in looks) / 2_000 > 0.7
    assert sum(d >= date(2026, 8, 27) for d in decisions) / 2_000 > 0.25  # the last four of 28 days
    assert sum(d < date(2026, 8, 17) for d in decisions) / 2_000 < 0.5
    assert sum(d.weekday() >= 5 for d in looks) / 2_000 < 0.2
    assert rng.day_in_window(last, last, late=True) == last


def test_nobody_opens_the_invitation_within_the_hour_or_after_the_deadline(world, monkeypatch):
    now = datetime(2026, 11, 10, 20, tzinfo=timezone.utc)
    monkeypatch.setattr(world.store, "now", now)
    invited = SimpleNamespace(closes=date(2026, 11, 12), worker=SimpleNamespace(row={"state": "AZ"}))
    visits = [world.enrollments._visit(invited, date(2026, 11, 10), late=False) for _ in range(500)]
    assert min(visits) >= now + timedelta(hours=1)
    assert max(visits) <= datetime(2026, 11, 13, 5, tzinfo=timezone.utc)  # an hour before midnight in Chicago


def test_the_office_is_closed_at_the_weekend_and_on_holidays():
    rng = Random(1)
    thanksgiving, saturday, sunday = date(2026, 11, 26), date(2026, 12, 5), date(2026, 12, 6)
    assert {rng.office_time(thanksgiving).date() for _ in range(20)} == {date(2026, 11, 30)}
    assert {rng.office_time(saturday).date() for _ in range(20)} == {date(2026, 12, 7)}
    assert {rng.office_time(sunday).date() for _ in range(20)} == {date(2026, 12, 8)}
    summer = [rng.office_time(date(2026, 7, 7)) - timedelta(hours=5) for _ in range(200)]
    assert all(8 <= m.hour < 18 for m in summer)


def test_agents_submit_during_office_hours(busy):
    by_agent = [b for b in busy.store.current["benefit"].values() if b["submitted_at"] and b["submission_type"] in ("BY_AGENT", "BY_OPERATOR", "BY_EMPLOYER_ADMIN")]  # fmt: skip
    assert len(by_agent) > 50
    for b in by_agent:
        moment = b["submitted_at"].astimezone(ZoneInfo("America/Chicago"))
        assert moment.weekday() < 5
        assert 8 <= moment.hour < 18


def test_who_is_still_deciding_has_often_looked_already(busy):
    deciding, missed = rules.without_an_answer(busy)
    assert len(deciding) > 15
    assert len(missed) > 50
    assert 0.25 < rules.have_logged_in(deciding) < 0.75
    assert 0.2 < rules.have_saved_something(busy, deciding) < 0.75
    assert 0.25 < rules.have_logged_in(missed) < 0.75


def test_a_plan_in_the_cart_is_looked_at_again_after_a_correction(busy):
    """What somebody submits is what the website shows at that moment, not what it showed when they first looked."""
    corrected = {c.plan_id for c in busy.feed.corrections if c.change == "CORRECTED"}
    withdrawn = {c.plan_id for c in busy.feed.corrections if c.change == "WITHDRAWN"}
    plans = {(p.plan_id, p.year): p for group in busy.feed.plans.values() for p in group}
    family = {k: len(v) > 1 for k, v in rules.members(busy).items()}
    for c in rules.coverages(busy):
        known, june = c.benefit["external_plan_id"], date(2026, 6, 1)
        if c.start.year == 2026 and known and rules.us_day(c.benefit["submitted_at"]) >= june:
            assert known not in withdrawn
            more = 500 if known in corrected else 0
            shown = (plans[known, 2026].deductible + more) * (2 if family[c.benefit["id"]] else 1)
            assert c.benefit["deductible"] == shown


@pytest.mark.parametrize(
    ("put_aside", "now", "start", "looks_again"),
    [
        pytest.param("2026-10-20", "2026-11-01T01:00", "2026-11-01", False, id="8 in the evening of 31 October in Chicago"),
        pytest.param("2026-10-20", "2026-11-01T03:00", "2026-11-01", True, id="10 in the evening is too late for 1 November"),
        pytest.param("2026-05-28", "2026-05-29T18:00", "2026-07-01", False, id="before the correction of the plans"),
        pytest.param("2026-05-28", "2026-06-02T18:00", "2026-07-01", True, id="corrected in the meantime"),
        pytest.param("2026-06-02", "2026-06-03T18:00", "2026-07-01", False, id="put aside after the correction"),
    ],
)  # fmt: skip
def test_a_plan_in_the_cart_is_looked_at_again_when_it_can_have_changed(
    monkeypatch, put_aside, now, start, looks_again
):
    world = simulate(SETTINGS, small_map())
    enrollments, waiting = world.enrollments, nobody_decided_yet(world)
    monkeypatch.setattr(world.store, "now", datetime.fromisoformat(f"{now}:00+00:00"))
    world.store.update("onboarding_period", waiting.row, is_active=True)
    waiting.effective, waiting.year = date.fromisoformat(start), 2026
    waiting.benefits, waiting.covered = (
        [{"created_at": datetime.fromisoformat(f"{put_aside}T18:00:00+00:00")}],
        [],
    )
    done = []
    monkeypatch.setattr(enrollments, "_change_mind", lambda *_: done.append("looked again"))
    monkeypatch.setattr(enrollments, "_check_out", lambda *_: done.append("checked out"))
    monkeypatch.setattr(enrollments.rng, "chance", lambda _: False)
    enrollments._choose(waiting)
    assert done == ["looked again" if looks_again else "checked out"]


@pytest.mark.parametrize(
    ("today", "day", "closes", "effective", "expected"),
    [
        pytest.param("2026-11-10", "2026-11-11", "2026-11-11", "2027-01-01", True, id="on the last day"),
        pytest.param("2026-11-10", "2026-11-12", "2026-11-11", "2027-01-01", False, id="after the window"),
        pytest.param("2026-04-29", "2026-04-30", "2026-05-20", "2026-05-01", True, id="before the start"),
        pytest.param("2026-04-30", "2026-05-01", "2026-05-20", "2026-05-01", False, id="after the start"),
        pytest.param("2026-05-29", "2026-06-01", "2026-06-20", "2026-07-01", False, id="after a correction of the plans"),
        pytest.param("2026-06-01", "2026-06-02", "2026-06-20", "2026-07-01", True, id="chosen after the correction"),
    ],
)  # fmt: skip
def test_the_office_submits_only_when_it_is_in_time(
    world, monkeypatch, today, day, closes, effective, expected
):
    monkeypatch.setattr(world.store, "now", datetime.fromisoformat(f"{today}T18:00:00+00:00"))
    waiting = SimpleNamespace(closes=date.fromisoformat(closes), effective=date.fromisoformat(effective))
    assert world.enrollments._can_wait_until(waiting, date.fromisoformat(day)) == expected


# ------------------------------------------------------------------ shapes that a real HR system shows
def test_nobody_is_made_older_or_younger_to_fit(world):
    """Who falls outside the range is drawn again. Otherwise all of them end up at the limit."""
    today, everybody = date(2026, 12, 15), world.employees.people
    ages = [people.age_on(everybody.working_age(today), today) for _ in range(20_000)]
    assert min(ages) == 19
    assert max(ages) > 68
    assert rules.piled_up(ages) < 2.5
    young = member(date(2006, 6, 1))
    partners = [people.age_on(everybody.partner(young, today, "SPOUSE").born, today) for _ in range(2_000)]
    assert min(partners) >= 19
    assert rules.piled_up(partners) < 2.5


@pytest.mark.parametrize("waiting_days", [0, 30, 60, 90])
def test_nobody_waits_more_than_90_days(waiting_days):
    """26 CFR 54.9815-2708. For every day in two years, because months differ in length."""
    for n in range(730):
        hired = date(2026, 1, 1) + timedelta(days=n)
        eligible = people.first_eligible_day(hired, waiting_days, date(2025, 1, 1))
        assert eligible.day == 1
        assert min(waiting_days, 60) <= (eligible - hired).days <= 90


def test_the_longest_serving_did_not_all_start_on_one_day(draft, monkeypatch):
    """In a quiet trade one in twelve would have been there for more than 28 years."""
    employer = next(e for e in draft.employers.all if draft.employees.by_employer.get(e.id))
    quiet = dataclasses.replace(employer.industry, turnover=0.05)
    monkeypatch.setattr(employer, "industry", quiet)
    monkeypatch.setattr(employer, "founded", date(1950, 1, 1))
    known = len(draft.store.created["employee"])
    draft.employees._import(employer, 1_000)
    hired = Counter(row["hire_date"] for _, row in draft.store.created["employee"][known:])
    assert min(hired) > "1998-10-01"
    assert max(hired.values()) <= 8


def test_people_start_and_stop_on_working_days(busy):
    """Two of seven days are weekend, so without a preference it would be 0.29. A few do start on a Saturday."""
    assert rules.on_a_weekend(busy, "hire_date") < 0.06
    assert rules.on_a_weekend(busy, "termination_date") < 0.08


def test_who_is_large_is_known_from_the_first_day_and_decided_again_every_december(monkeypatch):
    """Most companies here have about 50 people, so a mistake in the count changes a mark. In between it never changes: a
    fine depends on the year before."""
    counts, decide = defaultdict(set), Employees._decide_who_is_large

    def watched(self, employer, hours):
        counts[self.store.today].add(len(hours))
        decide(self, employer, hours)

    monkeypatch.setattr(Employees, "_decide_who_is_large", watched)
    world = simulate(dataclasses.replace(MANY, employers=40, employees=2_000), small_map())
    assert (
        max(counts[date(2026, 12, 2)]) == 12
    )  # one for each month, and only for those who were there all year
    assert rules.wrong_large_employer_marks(world) == 0
    entered, hours = {}, Counter()
    for moment, row in world.store.created["employee"]:
        if entered.setdefault(row["employer_id"], rules.us_day(moment)) == rules.us_day(moment):
            hours[row["employer_id"]] += 1_440 if row["employment_type"] == "FULL_TIME" else 1_040
    marks = [
        (c.key[0], rules.us_day(c.at), c.values["is_applicable_large_employer"])
        for c in world.store.changes
        if c.table == "employer" and "is_applicable_large_employer" in c.values
    ]
    on_entry = {company: mark for company, day, mark in marks if day == entered[company]}
    assert on_entry == {company: hours[company] >= 72_000 for company in entered}
    later = {day for company, day, _ in marks if day != entered[company]}
    assert later <= {date(2025, 12, 2), date(2026, 12, 2)}
    assert not any(employer.hours for employer in world.employers.all)  # the last look back was on 2 December


@pytest.mark.parametrize(
    ("full_time_by_month", "is_large"), [((49, 51), True), ((49, 50), False), ((70, 20), False), ((50,) * 12, True)]
)  # fmt: skip
def test_the_average_of_the_year_decides(draft, monkeypatch, full_time_by_month, is_large):
    company, none = draft.employers.all[0], draft.employers.all[1]
    monkeypatch.setattr(draft.employers, "all", [company, none])
    monkeypatch.setattr(company, "hours", [n * 120 * 12 for n in full_time_by_month])
    monkeypatch.setattr(none, "hours", [])
    before = none.row["is_applicable_large_employer"]
    draft.employees._look_back_on_the_year()
    assert company.row["is_applicable_large_employer"] is is_large
    assert company.hours == []  # a new year starts
    assert none.row["is_applicable_large_employer"] is before  # nothing to look back on


def somebody(world, **values):
    return next(
        w for w in world.employees.all if w.left is None and not w.employer.is_demo and all(w.row[k] == v for k, v in values.items())
    )  # fmt: skip


@pytest.mark.parametrize("hours", ["FULL_TIME", "PART_TIME"])
@pytest.mark.parametrize("wage_type", ["SALARY", "HOURLY"])
def test_a_promotion_is_a_raise_in_the_same_company(draft, wage_type, hours):
    worker = somebody(draft, wage_type=wage_type, employment_type=hours)
    company, results = worker.employer.id, set()
    for _ in range(40):
        before = dict(worker.row)
        draft.store.update("employee", worker.row, salary=60_000.0)
        draft.employees._promote(worker)
        after = worker.row
        results.add((after["wage_type"], after["employment_type"]))
        raised = after["salary"] / 60_000
        if hours == after["employment_type"]:
            assert 1.075 < raised < 1.185
        else:  # by the hour and part-time became full-time with a salary: more hours, and a raise
            assert 1.08 / 0.68 - 0.01 < raised < 1.18 / 0.45 + 0.01
        assert after["employer_id"] == company
        draft.store.update("employee", worker.row, **before)
    assert results == (
        {("SALARY", hours)} if wage_type == "SALARY" else {("HOURLY", hours), ("SALARY", "FULL_TIME")}
    )


def test_other_hours_bring_other_pay_but_not_the_same_share_for_everybody(draft):
    worker, shares = somebody(draft, employment_type="FULL_TIME"), set()
    for _ in range(20):
        draft.store.update("employee", worker.row, salary=100_000.0)
        draft.employees._change_hours(worker)
        assert worker.row["employment_type"] == "PART_TIME"
        shares.add(worker.row["salary"] / 100_000)
        draft.store.update("employee", worker.row, salary=50_000.0)
        draft.employees._change_hours(worker)
        assert worker.row["employment_type"] == "FULL_TIME"
        shares.add(50_000 / worker.row["salary"])
    assert len(shares) > 30
    assert min(shares) > 0.44
    assert max(shares) < 0.69


# ------------------------------------------------------------------ columns that a real company fills in more than one way
def values(world, table, column):
    return {row[column] for row in world.store.current[table].values()} - {None}


def test_labels_decide_the_class_where_an_employer_uses_them(busy):
    assert rules.outside_their_class(busy) == 0
    labels = {"Management", "Office", "Operations"}
    for table in ("employee", "employee_change_log", "insured", "class_definition_item"):
        assert values(busy, table, "custom_class_category") == labels, table


def test_a_promotion_brings_a_new_label_and_with_it_another_class(monkeypatch):
    world = simulate(SETTINGS, small_map())
    worker = next(w for w in world.employees.all if w.left is None and w.row["wage_type"] == "HOURLY")
    monkeypatch.setattr(worker.employer, "has_labels", True)
    monkeypatch.setattr(worker.employer, "grouping", "label")
    monkeypatch.setattr(world.employees.rng, "chance", lambda _: True)
    monkeypatch.setattr(world.enrollments, "class_changed", lambda _: None)
    world.employees._promote(worker)
    assert worker.row["wage_type"] == "SALARY"
    assert (worker.row["custom_class_category"], worker.row["class"]) == ("Management", "Management Staff")


def test_a_promotion_in_the_office_can_mean_management(draft, monkeypatch):
    worker = somebody(draft, wage_type="SALARY", employment_type="FULL_TIME")
    seen = []
    monkeypatch.setattr(draft.employees, "_new_job", lambda worker, *job: seen.append(job[:3]))
    monkeypatch.setitem(worker.row, "custom_class_category", "Office")
    for _ in range(40):
        draft.employees._promote(worker)
    assert set(seen) == {("SALARY", "FULL_TIME", "Office"), ("SALARY", "FULL_TIME", "Management")}
    monkeypatch.setitem(worker.row, "custom_class_category", None)  # this employer has no labels
    draft.employees._promote(worker)
    assert seen[-1] == ("SALARY", "FULL_TIME", None)


@pytest.mark.parametrize(("grouping", "times"), [("hours", 1), ("one", 0)])
def test_only_another_class_can_change_the_coverage(draft, monkeypatch, grouping, times):
    worker, calls = somebody(draft, employment_type="FULL_TIME"), []
    monkeypatch.setattr(worker.employer, "grouping", grouping)
    monkeypatch.setitem(worker.row, "class", {"hours": "Full-Time", "one": "All Employees"}[grouping])
    monkeypatch.setattr(draft.enrollments, "class_changed", calls.append)
    draft.employees._change_hours(worker)
    assert calls == [worker] * times


def test_part_time_staff_count_by_their_hours(draft, monkeypatch):
    """One full-time employee is 1,440 hours a year for this law, however long the week is."""
    company, today = draft.employers.all[0], draft.store.today
    staff = [
        ("FULL_TIME", None),
        ("PART_TIME", None),
        ("PART_TIME", today),
        ("FULL_TIME", today - timedelta(days=1)),
    ]
    workers = [SimpleNamespace(row={"employment_type": hours}, left=left) for hours, left in staff]
    monkeypatch.setitem(draft.employees.by_employer, company.id, workers)
    assert draft.employees._hours(company) == 1_440 + 1_040 + 1_040


def test_employers_differ_in_what_they_agreed_on(busy):
    assert len(values(busy, "employer", "consultation_link")) > 1
    assert len(values(busy, "employer", "enrollment_team_responsibilities")) > 1
    assert values(busy, "provider_preference", "provider_type") == {"individual", "organization"}
    assert values(busy, "benefit", "is_monthly_auto_pay_date_end_of_month") == {True, False}
    for b in busy.store.current["benefit"].values():
        if b["is_monthly_auto_pay_date_end_of_month"]:
            assert b["monthly_auto_pay_date"] is None
            assert b["auto_pay_status"].startswith("SET_UP")


def test_the_link_for_a_call_follows_the_account_manager(monkeypatch):
    world = simulate(SETTINGS, small_map())
    row, users = world.employers.all[0].row, world.store.current["user"]
    before = row["csm_user_id"]
    monkeypatch.setattr(
        world.employers.rng, "pick", lambda people: next(p for p in people if p["id"] != before)
    )
    world.employers._new_manager(world.employers.all[0])
    manager = users[(row["csm_user_id"],)]
    assert manager["id"] != before
    assert row["consultation_link"].endswith(f"/{manager['first_name']}-{manager['last_name']}".lower())


@pytest.mark.parametrize(
    ("start", "expected"), [(date(2027, 1, 1), "JANUARY"), (date(2027, 5, 1), "MID_YEAR")]
)
def test_a_prospect_says_when_in_the_year_it_wants_to_start(start, expected):
    employers = simulate(SETTINGS, small_map()).employers
    employers._create(99, 0, start, "Example", "prospect")
    row = employers.all[-1].row
    assert (row["prospect_coverage_start_date"], row["prospect_transition_time"]) == (str(start), expected)


def test_only_a_number_for_companies_as_tax_number(busy):
    """Whoever has staff needs an EIN. The other kind (ITIN) is for people without a social security number."""
    assert values(busy, "employer", "tax_id_type") == {"EIN"}


def reports_an_own_plan(household):
    world = simulate(SETTINGS, small_map())
    enrollments, reporter = world.enrollments, nobody_decided_yet(world)
    world.store.update("onboarding_period", reporter.row, is_active=True)
    for person in household[1:]:
        world.employees._add_dependent(reporter.worker, person)
    rows = [enrollments._insured_row(reporter.worker, person, reporter.row) for person in household[1:]]
    reporter.insured = [(household[0], reporter.insured[0][1]), *zip(household[1:], rows, strict=True)]
    reporter.worker.last_plan = None  # never had a plan here
    enrollments._report_own_plan(reporter)
    enrollments._report(reporter, reporter.benefits[0], manual=True)
    return reporter


@pytest.mark.parametrize(
    ("household", "policy"),
    [
        pytest.param([member(date(1955, 1, 1))], "MEDICARE", id="alone"),
        pytest.param([member(date(1955, 1, 1)), member(date(1966, 1, 1), "SPOUSE")], "MEDICARE_IFP", id="with a younger partner"),
        pytest.param([member(date(1966, 1, 1)), member(date(1955, 1, 1), "SPOUSE")], "MEDICARE_IFP", id="with an older partner"),
        pytest.param([member(date(1966, 1, 1)), member(date(1970, 1, 1), "SPOUSE")], "IFP", id="nobody is 65"),
    ],
)  # fmt: skip
def test_who_reports_an_own_plan_from_65_on_reports_medicare(household, policy):
    reporter = reports_an_own_plan(household)
    benefit = reporter.benefits[0]
    assert benefit["plan_policy_type"] == policy
    assert benefit["is_combined_plan"] == (policy == "MEDICARE_IFP")
    if policy != "IFP":
        assert benefit["external_plan_id"] is None
        assert benefit["self_report_type"] == "NEW_ENTRY"
        assert "Medicare" in benefit["carrier_name"]
        assert len(reporter.covered) == len(household)
        assert benefit["employee_monthly_contribution"] + benefit["employer_monthly_contribution"] == pytest.approx(benefit["premium"])  # fmt: skip


def test_a_child_who_turns_26_this_year_is_not_on_a_combined_plan():
    """The application can't take a child off a plan that it doesn't know."""
    parent, young, grown = (
        member(date(1960, 1, 1)),
        member(date(2010, 1, 1), "CHILD"),
        member(date(2001, 7, 1), "CHILD"),
    )
    reporter = reports_an_own_plan([parent, young, grown])
    assert [person for person, _ in reporter.covered] == [parent, young]


# ------------------------------------------------------------------ days are days in the US
@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 12, 1, 3, tzinfo=timezone.utc), date(2026, 11, 30)),  # 9 in the evening in Chicago
        (datetime(2026, 12, 1, 6, tzinfo=timezone.utc), date(2026, 12, 1)),
        (datetime(2026, 7, 1, 4, 59, tzinfo=timezone.utc), date(2026, 6, 30)),
        (datetime(2026, 7, 1, 5, tzinfo=timezone.utc), date(2026, 7, 1)),  # summer time: midnight is earlier
    ],
)
def test_today_is_the_day_where_the_employers_are(world, monkeypatch, moment, expected):
    monkeypatch.setattr(world.store, "now", moment)
    assert world.store.today == expected


def test_midnight_is_earlier_in_summer():
    assert Store.midnight(date(2026, 1, 1)) == datetime(2026, 1, 1, 6, tzinfo=timezone.utc)
    assert Store.midnight(date(2026, 7, 1)) == datetime(2026, 7, 1, 5, tzinfo=timezone.utc)


@pytest.mark.parametrize(("hour", "in_time"), [(2, True), (7, False)])
def test_a_choice_in_the_last_evening_of_a_month_is_in_time(world, monkeypatch, hour, in_time):
    monkeypatch.setattr(world.store, "now", datetime(2026, 12, 1, hour, tzinfo=timezone.utc))
    december = SimpleNamespace(effective=date(2026, 12, 1), year=2026)
    assert world.enrollments._start_after_the_choice(december) == in_time


def test_plans_start_and_end_at_midnight_in_the_us(busy):
    """Never in the evening before: the reports would show a day of coverage that didn't exist."""
    chicago, checked = ZoneInfo("America/Chicago"), 0
    plans = {c.benefit["id"]: c for c in rules.coverages(busy) if c.is_in_force}
    for change in busy.store.changes:
        plan = plans.get(change.key[0]) if change.table == "benefit" and change.op == "U" else None
        if plan and change.values.get("status") in ("ACTIVE", "ENDED"):
            day = change.at.astimezone(chicago).date()
            first_day = plan.start if change.values["status"] == "ACTIVE" else plan.end + timedelta(days=1)
            assert day >= first_day
            checked += 1
    assert checked > 100


def test_a_window_that_nobody_answers_closes_at_midnight(busy):
    windows, checked = busy.store.current["onboarding_period"], 0
    for change in busy.store.changes:
        if change.table == "onboarding_period" and change.values.get("is_active") is False:
            closed = date.fromisoformat(windows[change.key]["onboarding_until"]) + timedelta(days=1)
            assert change.at <= Store.midnight(closed)
            checked += change.at == Store.midnight(closed)
    assert checked > 10


# ------------------------------------------------------------------ the rules themselves
@pytest.mark.parametrize(
    ("state", "hours", "year", "expected"),
    [
        ("AZ", "FULL_TIME", 2026, 31_600),  # 15.15 x 2,080 = 31,512
        ("AZ", "PART_TIME", 2026, 15_800),  # 15.15 x 1,040 = 15,756
        ("OH", "FULL_TIME", 2025, 22_300),  # 10.70 x 2,080 = 22,256
        ("TX", "FULL_TIME", 2027, 15_100),  # 7.25 x 2,080 = 15,080
        ("AZ", "FULL_TIME", 2030, 32_600),  # not known yet, so the wage of 2027: 15.65 x 2,080 = 32,552
    ],
)
def test_the_least_somebody_may_earn(state, hours, year, expected):
    assert lowest_pay(state, hours, year) == expected


@pytest.mark.parametrize(("hour", "expected"), [(3, 0), (7, 1)])
def test_a_new_minimum_wage_counts_from_midnight_in_the_us(hour, expected):
    """31,000 dollars are enough in Arizona in 2025 and too little in 2026. At 3:00 UTC it is still 31 December."""
    row = {"id": "a", "salary": 31_000.0, "state": "AZ", "employment_type": "FULL_TIME", "termination_date": "2025-12-31"}  # fmt: skip
    created = {"employee": [(datetime(2026, 1, 1, hour, tzinfo=timezone.utc), row)]}
    store = SimpleNamespace(created=created, changes=[], current={"employee": {("a",): row}})
    assert rules.underpaid(SimpleNamespace(store=store, settings=SETTINGS)) == expected


def staff_of(full_time, part_time, entered, change=None):
    """A company with nobody but these, all entered on one day. `change` happens to the first of them."""
    people = [{"id": str(i), "employer_id": "c", "employment_type": "FULL_TIME" if i < full_time else "PART_TIME",
               "termination_date": None} for i in range(full_time + part_time)]  # fmt: skip
    moment = datetime.fromisoformat(f"{entered}T18:00:00+00:00")
    changes = []
    if change:
        changes = [SimpleNamespace(table="employee", op="U", key=("0",), at=datetime.fromisoformat(change[0]), values=change[1])]  # fmt: skip
    return SimpleNamespace(
        created={"employee": [(moment, p) for p in people]},
        changes=changes,
        current={"employee": {(p["id"],): p for p in people}, "employer": {("c",): {"id": "c"}}},
    )


@pytest.mark.parametrize(
    ("store", "is_large"),
    [
        pytest.param(staff_of(50, 0, "2026-12-08"), True, id="50 full-time, entered after the last count"),
        pytest.param(staff_of(49, 1, "2026-12-08"), False, id="part-time is less than one"),
        # 20 hours a week are 1,040 a year, and the law counts 1,440 as one: 13 of them are 9.4 and 14 are 10.1.
        pytest.param(staff_of(40, 13, "2026-12-08"), False, id="40 and 9.4 are 49.4"),
        pytest.param(staff_of(40, 14, "2026-12-08"), True, id="40 and 10.1 are 50.1"),
        # Entered on 5 October: they were there on 1 November and 1 December, so that is what the average is made of.
        pytest.param(staff_of(50, 0, "2026-10-05", ("2026-11-10T18:00:00+00:00", {"termination_date": "2026-11-20"})), False,
                     id="50 and 49 are 49.5"),
        pytest.param(staff_of(50, 0, "2026-10-05", ("2026-11-10T18:00:00+00:00", {"termination_date": "2026-12-01"})), True,
                     id="the last day still counts"),
        pytest.param(staff_of(49, 2, "2026-10-05", ("2026-11-10T18:00:00+00:00", {"employment_type": "PART_TIME"})), True,
                     id="50.4 and 50.2, not 50.4 and 48"),
        pytest.param(staff_of(50, 0, "2026-10-05", ("2026-12-01T07:00:00+00:00", {"employment_type": "PART_TIME"})), True,
                     id="changed after midnight on the first of the month"),
        pytest.param(staff_of(50, 0, "2026-10-05", ("2026-12-01T05:00:00+00:00", {"employment_type": "PART_TIME"})), False,
                     id="changed in the evening before it"),
    ],
)  # fmt: skip
def test_who_is_a_large_employer(store, is_large):
    for mark, broken in ((is_large, 0), (not is_large, 1), (None, 1)):
        store.current["employer"]["c",]["is_applicable_large_employer"] = mark
        assert rules.wrong_large_employer_marks(SimpleNamespace(store=store, settings=SETTINGS)) == broken


@pytest.mark.parametrize(
    ("employer_starts", "hired", "eligible", "expected"),
    [
        pytest.param("2026-01-01", "2026-04-02", "2026-07-01", 0, id="90 days"),
        pytest.param("2026-01-01", "2026-04-01", "2026-07-01", 1, id="91 days"),
        pytest.param("2026-07-01", "2015-03-02", "2026-07-01", 0, id="the employer itself starts later"),
        pytest.param(
            "2026-07-01", "2015-03-02", "2026-08-01", 1, id="later than the employer without a reason"
        ),
    ],
)
def test_who_waits_too_long(employer_starts, hired, eligible, expected):
    current = {
        "open_enrollment_period": {1: {"employer_id": "c", "effective_from": "2027-01-01"},
                                   2: {"employer_id": "c", "effective_from": employer_starts}},
        "employee": {1: {"employer_id": "c", "hire_date": hired, "eligible_from": eligible}},
    }  # fmt: skip
    assert rules.waited_too_long(SimpleNamespace(store=SimpleNamespace(current=current))) == expected


def test_ages_that_pile_up_at_a_limit_are_noticed():
    ages = [age for age in range(20, 60) for _ in range(100)]
    assert rules.piled_up(ages) == 2  # nobody is 19 here, so 20 has one neighbour of the same size
    assert rules.piled_up([*ages, *[20] * 300]) == 8


def first(rows, **values):
    return next(r for r in rows.values() if all(r[k] == v for k, v in values.items()))


def test_every_rule_notices_a_broken_row(busy, monkeypatch):
    """A check that can't fail is worth nothing, so break each rule once."""
    now = busy.store.current
    plan = next(c for c in rules.coverages(busy) if c.is_in_force and c.start == date(2026, 1, 1))
    by_the_employee = next(c for c in rules.coverages(busy) if c.benefit["submission_type"] == "BY_EMPLOYEE")
    worker = now["employee"][(plan.period["employee_id"],)]
    first_version = next(row for _, row in busy.store.created["employee"] if row["id"] == worker["id"])
    homes = rules.households(busy)
    alone = next(
        p for p in now["onboarding_period"].values() if len(homes[p["id"]]) == 1 and not p["is_waived"]
    )
    man = first(now["employee"], gender="MALE")
    church = first(now["employer"], is_demo=False)
    small = first(now["employer"], is_applicable_large_employer=False)
    prospect = first(now["employer"], is_applicable_large_employer=None)
    long_ago = date.fromisoformat(worker["hire_date"]) + timedelta(days=90)
    silver = next(p for g in busy.feed.plans.values() for p in g if p.metal == "silver" and not p.is_hsa)
    everybody = [p for g in busy.feed.plans.values() for p in g]

    def no_because(reason):
        return [(alone, "is_waived", True), (alone, "waived_reason", reason)]

    broken_rows = (
        (rules.covered_after_leaving, [(worker, "termination_date", "2026-01-20")]),
        (rules.eligible_after_leaving, [(worker, "termination_date", "2025-01-20"), (worker, "eligible_until", "2026-12-31")]),
        (rules.still_in_progress_for_leavers, [(worker, "termination_date", "2026-12-31"), (plan.benefit, "status", "READY_TO_APPLY")]),
        (rules.started_before_the_choice, [(plan.benefit, "submitted_at", at(date(2026, 1, 1), 7))]),
        (rules.chosen_after_the_deadline, [(plan.period, "onboarding_until", "2025-01-31")]),
        (rules.opened_after_the_start, [(plan.period, "onboarding_from", "2026-01-01")]),
        (rules.decided_without_looking, [(by_the_employee.period, "last_user_login", None)]),
        (rules.decided_without_looking, [(by_the_employee.period, "last_user_login", by_the_employee.benefit["submitted_at"] - timedelta(days=2))]),
        (rules.waited_too_long, [(worker, "eligible_from", str(max(long_ago, date(2026, 1, 1)) + timedelta(days=1)))]),
        (rules.wrong_large_employer_marks, [(small, "is_applicable_large_employer", True)]),
        (rules.wrong_large_employer_marks, [(prospect, "is_applicable_large_employer", False)]),
        (rules.wrong_premiums, [(plan.benefit, "premium", plan.benefit["premium"] + 0.02)]),
        (rules.spouses_plan_without_spouse, no_because("Covered by a spouse's plan")),
        (rules.parents_plan_too_old, [*no_because("Covered by a parent's plan"), (homes[alone["id"]][0], "date_of_birth", "1990-01-01")]),
        (rules.medicare_too_young, [*no_because("Has Medicare"), (homes[alone["id"]][0], "date_of_birth", "1990-01-01")]),
        (rules.underpaid, [(first_version, "salary", 9_000.0)]),  # reads the whole history
        (rules.hired_too_young, [(worker, "hire_date", worker["date_of_birth"])]),
        (rules.hired_before_the_company, [(worker, "hire_date", "1950-01-01")]),
        (rules.impossible_pregnancies, [(man, "is_pregnant", True)]),
        (rules.outside_their_class, [(worker, "class", "Board of Directors")]),
        (rules.odd_company_names, [(church, "name", "Bennett & Sons Fellowship"), (church, "naics_code", "813110")]),
    )  # fmt: skip
    for rule, changes in broken_rows:
        with monkeypatch.context() as patch:
            assert rule(busy) == 0, rule.__name__
            for row, column, value in changes:
                patch.setitem(row, column, value)
            assert rule(busy) > 0, rule.__name__
    monkeypatch.setattr(silver, "is_hsa", True)
    monkeypatch.setattr(silver, "out_of_pocket_max", 9_000)
    assert rules.wrong_hsa_flags(everybody) == 1


def test_two_plans_and_a_grown_up_child_are_noticed(busy, monkeypatch):
    by_employee = defaultdict(list)
    for c in rules.coverages(busy):
        if c.is_in_force:
            by_employee[c.period["employee_id"]].append(c)
    first_plan = min(next(own for own in by_employee.values() if len(own) > 1), key=lambda c: c.start)
    monkeypatch.setitem(first_plan.period, "effective_until", "2027-12-31")
    assert rules.two_plans_on_one_day(busy) == 1

    covered = rules.members(busy)
    in_force = (m for c in rules.coverages(busy) if c.is_in_force for m in covered[c.benefit["id"]])
    child = next(m for m in in_force if m["subtype"] == "CHILD")
    monkeypatch.setitem(child, "date_of_birth", "1995-01-01")
    assert rules.children_covered_too_long(busy) >= 1


# ------------------------------------------------------------------ the checks don't believe the generator
def test_the_checks_share_no_calculation_with_the_generator():
    """What they may import: the types of the tables, the settings, and the published prices that are the target."""
    allowed = {
        rules: {"Plan", "World", "Row"},
        profile: {"rules", "KFF_TARGETS", "MARITAL_STATUS_ADDED", "ROOT", "at", "World"},
    }
    for module, names in allowed.items():
        tree = ast.parse(Path(str(module.__file__)).read_text(encoding="utf-8"))
        imported = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("tools.data_generator")
            for alias in node.names
        }
        assert imported <= names, module.__name__


def real_npi(first_nine: int) -> int:
    return next(n for n in range(first_nine * 10, first_nine * 10 + 10) if rules.could_be_a_real_npi(n))


# Somebody makes a mistake in the generator: what they break, how, and which check has to notice.
MISTAKES = [
    (people, "age_on", lambda born, day: day.year - born.year, "Premiums that differ from the price list"),
    (people, "first_eligible_day", lambda hired, waiting_days, employer_starts: max(employer_starts, people.first_of_next_month(hired + timedelta(days=waiting_days))),
     "Employees who wait more than 90 days"),
    (people, "end_of_month", lambda day: date(day.year, 12, 31), "Plans still in force after somebody left"),
    (plans, "tobacco_prices", lambda prices, carrier: prices, "Premiums that differ from the price list"),
    (plans, "HSA_LIMITS", {2026: (0, 10_600), 2027: (0, 12_000)}, "Plans with a wrong HSA mark"),
    (plans, "ALWAYS_HSA", (), "Plans with a wrong HSA mark"),
    (plans, "LEGAL_OUT_OF_POCKET_LIMIT", {2026: 11_000, 2027: 12_000}, "Plans above the legal out-of-pocket limit"),
    (plans, "AGE_CURVE", np.array([1.0] * 65 + [3.0]), "Largest distance from the federal age curve"),
    (reference_lists, "MINIMUM_WAGE", {s: {2025: 7.25, 2026: 7.25, 2027: 7.25} for s in ("AZ", "TX")},
     "Employees below the minimum wage of their state and year"),
    (reference_lists, "HOURS_A_YEAR", {"FULL_TIME": 1_040, "PART_TIME": 1_040},
     "Employees below the minimum wage of their state and year"),
    (reference_lists, "COMPANY_WORDS", tuple(f"Town of {word}" for word in reference_lists.COMPANY_WORDS), "Odd or double company names"),
    (enrollment, "invalid_npi", real_npi, "Provider numbers that could be real"),
]  # fmt: skip


def noticed(settings: Settings) -> set[str]:
    return {c.name for c in profile.checks(simulate(settings, small_map())) if not c.passed}


@pytest.mark.parametrize(("home", "name", "wrong", "check"), MISTAKES, ids=[m[1] for m in MISTAKES])
def test_a_mistake_in_the_generator_is_noticed(monkeypatch, home, name, wrong, check):
    """The mistake is made in every module that uses the function, so also in the checks if they ever borrow it again."""
    right = getattr(home, name)
    for module in [m for n, m in sys.modules.items() if n.startswith("tools.data_generator.")]:
        if vars(module).get(name) is right:
            monkeypatch.setattr(module, name, wrong)
    assert check in noticed(dataclasses.replace(MANY, employees=300, plans_per_state_year=48))


def test_a_wrong_price_for_people_who_smoke_is_noticed(monkeypatch):
    monkeypatch.setattr(plans.Carrier, "tobacco_factor", property(lambda carrier: 1.25))
    assert "Premiums that differ from the price list" in noticed(dataclasses.replace(MANY, employees=300))
