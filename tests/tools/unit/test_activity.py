"""The live activity must leave the HR application as tidy as it found it.

The statements run on an in-memory SQLite copy of a small generated world. That proves what they do to the rows. It does
not prove that Postgres accepts every type; only a run on the platform does.
"""

import re
import sqlite3
from datetime import date, datetime, timedelta, timezone

import pytest

from src.sources.hr.tables import PRIMARY_KEYS, TABLES
from tests.tools.unit.test_data_generator import small_map
from tools.activity import ACTIONS, HrApplication, class_of, family_unit
from tools.data_generator import rules
from tools.data_generator.people import first_eligible_day
from tools.data_generator.reference_lists import WAITING_DAYS
from tools.data_generator.settings import Settings
from tools.data_generator.simulation import simulate

END = date(2026, 12, 15)
NEW_YEAR = datetime(2027, 1, 4, 15, tzinfo=timezone.utc)  # a Monday
IN_FORCE = "status IN ('ENROLLMENT_CONFIRMED', 'ACTIVE')"


class Cursor:
    """Speaks just enough psycopg2 for the activity: its placeholders, and rows as dictionaries."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.found = connection.cursor()

    def execute(self, sql, params=None):
        sql = re.sub(r"%\((\w+)\)s", r":\1", sql).replace("%s", "?")
        self.found.execute(sql, params if isinstance(params, dict) else tuple(params or ()))

    @property
    def rowcount(self):
        return self.found.rowcount

    def _row(self, values):
        return {c[0]: v for c, v in zip(self.found.description, values, strict=True)}

    def fetchone(self):
        values = self.found.fetchone()
        return None if values is None else self._row(values)

    def fetchall(self):
        return [self._row(values) for values in self.found.fetchall()]


@pytest.fixture(scope="module")
def world():
    return simulate(Settings(5, END, ("AZ", "TX"), 8, 24, 40, 600), small_map())


def copy_of(world):
    """The finished tables in a database of their own."""
    db = sqlite3.connect(":memory:")
    db.create_function("now", 0, lambda: "2027-01-04 15:00:00+00")
    db.execute("ATTACH ':memory:' AS app")
    for table in TABLES:
        columns = world.store.columns[table]
        db.execute(f'CREATE TABLE app."{table}" ({", ".join(f"{chr(34)}{c}{chr(34)}" for c in columns)})')
        rows = [[str(v) if isinstance(v, (list, datetime)) else v for v in r.values()] for r in world.store.current[table].values()]  # fmt: skip
        db.executemany(f'INSERT INTO app."{table}" VALUES ({", ".join("?" * len(columns))})', rows)
    db.execute("CREATE INDEX app.by_period ON insured (period_id)")
    db.execute("CREATE INDEX app.by_dependent ON insured (dependent_id)")
    return Cursor(db)


@pytest.fixture
def cur(world):
    return copy_of(world)


def read(cur, sql, *params):
    cur.execute(sql, params)
    return cur.fetchall()


def number(cur, sql, *params):
    return next(iter(read(cur, sql, *params)[0].values()))


# ------------------------------------------------------------------ the night
def test_a_night_closes_windows_and_starts_and_ends_plans(cur):
    old = "SELECT count(*) FROM app.benefit b JOIN app.onboarding_period p ON p.id = b.period_id WHERE "
    # What is in progress on 15 December is confirmed by now as well.
    to_start = number(
        cur, old + "status NOT IN ('IN_CART', 'ACTIVE', 'ENDED') AND effective_from = '2027-01-01'"
    )
    running = number(cur, old + "status = 'ACTIVE' AND effective_until = '2026-12-31'")
    assert to_start > 0
    assert running > 0

    done = HrApplication(cur, 1, NEW_YEAR).night()

    assert done["plans started"] == to_start
    assert done["plans ended"] >= running
    assert number(cur, old + f"{IN_FORCE} AND effective_until < '2027-01-04'") == 0
    assert number(cur, old + "status = 'ENROLLMENT_CONFIRMED' AND effective_from <= '2027-01-04'") == 0
    assert (
        number(
            cur,
            "SELECT count(*) FROM app.onboarding_period WHERE is_active AND onboarding_until < '2027-01-04'",
        )
        == 0
    )
    still_paying = """SELECT count(*) FROM app.carrier_application a JOIN app.benefit b ON b.id = a.benefit_id
                      WHERE b.status = 'ENDED' AND a.status NOT IN ('TERMINATED', 'CANCELLED')"""
    assert number(cur, still_paying) == 0


def test_a_second_night_on_the_same_day_changes_nothing(cur):
    app = HrApplication(cur, 1, NEW_YEAR)
    app.night()
    assert set(app.night().values()) == {0}


IN_PROGRESS = "b.status IN ('READY_TO_APPLY', 'AWAITING_MEDICAL', 'AWAITING_EMPLOYEE', 'CARRIER_APPLICATION_SENT', 'AWAITING_PAYMENT')"
PLANS = """SELECT b.*, p.effective_from, p.enrollment_tags, a.id AS application, a.status AS application_status,
                  a.policy_status, a.payment_status, a.policy_id, a.issuer_member_id, a.effectuated_at
           FROM app.benefit b JOIN app.onboarding_period p ON p.id = b.period_id
           LEFT JOIN app.carrier_application a ON a.benefit_id = b.id"""


def test_no_application_waits_for_ever(cur):
    """The generated history ends in the middle of the work. Three weeks later all of it must be done."""
    waiting = {b["id"]: b for b in read(cur, f"{PLANS} WHERE {IN_PROGRESS}")}
    assert {b["status"] for b in waiting.values()} >= {"READY_TO_APPLY", "CARRIER_APPLICATION_SENT"}
    HrApplication(cur, 1, NEW_YEAR).night()
    assert read(cur, f"{PLANS} WHERE {IN_PROGRESS}") == []
    after = [b for b in read(cur, PLANS) if b["id"] in waiting]
    assert len(after) == len(waiting)  # one application for each plan, not two
    for b in after:
        running = b["effective_from"] <= "2027-01-04"
        assert b["status"] == ("ACTIVE" if running else "ENROLLMENT_CONFIRMED")
        assert b["member_id"]
        assert b["submitted_at"] < b["application_sent_at"] <= b["enrollment_confirmed_at"]
        assert (b["application"] is not None) == (b["benefit_type"] == "MAJOR_MEDICAL")
        if b["application"]:
            assert (b["application_status"], b["policy_status"]) == ("EFFECTUATED", "EFFECTUATED")
            assert b["payment_status"] == ("PAID" if running else "PAID_BINDER")
            assert b["policy_id"]
            assert b["issuer_member_id"] == b["member_id"]
            assert b["effectuated_at"]
        if waiting[b["id"]]["status"] == "AWAITING_EMPLOYEE":
            assert b["enrollment_tags"] == "{}"  # nobody waits for the employee any more


def test_an_application_takes_its_time(world):
    """Sent after five days, confirmed after two weeks, and not a minute before."""
    now = datetime(2026, 12, 18, 15, tzinfo=timezone.utc)
    seen = set()
    for minutes_too_young in (0, 1):
        cur = copy_of(world)
        for status, days in (("READY_TO_APPLY", 5), ("CARRIER_APPLICATION_SENT", 14)):
            on_the_edge = read(cur, "SELECT id FROM app.benefit WHERE status = ? ORDER BY id LIMIT 1", status)[0]["id"]  # fmt: skip
            chosen = now - timedelta(days=days) + timedelta(minutes=minutes_too_young)
            cur.execute("UPDATE app.benefit SET submitted_at = %s WHERE id = %s", (str(chosen), on_the_edge))
        before = {b["id"]: b for b in read(cur, f"{PLANS} WHERE {IN_PROGRESS}")}
        HrApplication(cur, 1, now).night()
        for b in (b for b in read(cur, PLANS) if b["id"] in before):
            old = before[b["id"]]["status"]
            if b["submitted_at"] <= "2026-12-04 15:00:00+00:00":
                expected = "ENROLLMENT_CONFIRMED"
            elif b["submitted_at"] <= "2026-12-13 15:00:00+00:00" and old in ("READY_TO_APPLY", "AWAITING_MEDICAL", "AWAITING_EMPLOYEE"):  # fmt: skip
                expected = "CARRIER_APPLICATION_SENT"
            else:
                expected = old
            assert b["status"] == expected, b["submitted_at"]
            seen.add((old, expected))
    assert ("READY_TO_APPLY", "CARRIER_APPLICATION_SENT") in seen
    assert ("READY_TO_APPLY", "READY_TO_APPLY") in seen
    assert ("CARRIER_APPLICATION_SENT", "ENROLLMENT_CONFIRMED") in seen
    assert ("CARRIER_APPLICATION_SENT", "CARRIER_APPLICATION_SENT") in seen


def test_one_night_makes_up_for_all_the_nights_that_were_missed(world):
    """Also for a plan that started and ended while nobody looked: it was confirmed in time, so it did run."""
    every_night, one_night = copy_of(world), copy_of(world)
    december = read(
        one_night,
        f"SELECT b.id, b.period_id FROM app.benefit b JOIN app.carrier_application a ON a.benefit_id = b.id WHERE {IN_PROGRESS} ORDER BY b.submitted_at, b.id LIMIT 1",
    )[0]
    for cur in (every_night, one_night):
        cur.execute(
            "UPDATE app.onboarding_period SET effective_from = '2026-12-01', effective_until = '2026-12-31' WHERE id = %s",
            (december["period_id"],),
        )
    for days in range(20):
        HrApplication(every_night, 1, datetime(2026, 12, 16, 15, tzinfo=timezone.utc) + timedelta(days=days)).night()  # fmt: skip
    HrApplication(one_night, 1, NEW_YEAR).night()
    state = """SELECT b.id, b.status, p.is_active, a.status AS application, a.policy_status, a.payment_status
               FROM app.benefit b JOIN app.onboarding_period p ON p.id = b.period_id
               LEFT JOIN app.carrier_application a ON a.benefit_id = b.id ORDER BY b.id"""
    assert read(one_night, state) == read(every_night, state)
    ended = next(b for b in read(one_night, state) if b["id"] == december["id"])
    assert (ended["status"], ended["application"]) == ("ENDED", "TERMINATED")


def test_the_new_year_starts_at_midnight_where_the_employers_are(cur):
    """At 3:00 UTC on 1 January it is 9 in the evening of 31 December in Chicago."""
    evening = HrApplication(cur, 1, datetime(2027, 1, 1, 3, tzinfo=timezone.utc))
    assert evening.today == date(2026, 12, 31)
    cur.execute(
        "UPDATE app.onboarding_period SET is_active = true, onboarding_until = '2026-12-31' WHERE id = (SELECT min(id) FROM app.onboarding_period)"
    )
    last_day = (
        "SELECT count(*) FROM app.onboarding_period WHERE is_active AND onboarding_until = '2026-12-31'"
    )
    still_deciding = number(cur, last_day)
    assert still_deciding >= 1
    done = evening.night()
    assert (done["plans started"], done["plans ended"], done["policies ended"]) == (0, 0, 0)
    assert done["raises to the minimum wage"] == 0
    assert number(cur, last_day) == still_deciding

    done = HrApplication(cur, 1, datetime(2027, 1, 1, 6, tzinfo=timezone.utc)).night()
    assert min(done["plans started"], done["plans ended"], done["policies ended"]) > 0
    assert done["raises to the minimum wage"] > 0
    assert number(cur, last_day) == 0


# What the law asks for in 2027: 15.65 and 7.25 dollars an hour, for 2,080 or 1,040 hours.
LEAST = {
    ("AZ", "FULL_TIME"): 32_552,
    ("AZ", "PART_TIME"): 16_276,
    ("TX", "FULL_TIME"): 15_080,
    ("TX", "PART_TIME"): 7_540,
}


def test_the_new_year_brings_the_new_minimum_wage(cur):
    def too_little():
        return {
            e["id"]: e
            for e in read(cur, "SELECT * FROM app.employee")
            if e["salary"] < LEAST[e["state"], e["employment_type"]]
        }

    poor = sorted(e["id"] for e in too_little().values() if e["termination_date"] is None)
    assert len(poor) >= 2
    gone, on_notice = poor[:2]
    cur.execute("UPDATE app.employee SET termination_date = '2027-01-03' WHERE id = %s", (gone,))
    cur.execute("UPDATE app.employee SET termination_date = '2027-01-04' WHERE id = %s", (on_notice,))

    HrApplication(cur, 1, NEW_YEAR).night()

    left = too_little()
    assert gone in left  # who left yesterday gets nothing; who works today for the last time does
    assert all(e["termination_date"] and e["termination_date"] < "2027-01-04" for e in left.values())


def test_a_window_is_open_on_its_last_day(cur):
    last_day = number(cur, "SELECT max(onboarding_until) FROM app.onboarding_period WHERE is_active")
    until = date.fromisoformat(last_day)
    HrApplication(cur, 1, datetime(until.year, until.month, until.day, 9, tzinfo=timezone.utc)).night()
    assert (
        number(
            cur,
            "SELECT count(*) FROM app.onboarding_period WHERE is_active AND onboarding_until = ?",
            last_day,
        )
        > 0
    )


# ------------------------------------------------------------------ the day
def somebody(cur, monkeypatch, where):
    """Lets the next action happen to an employee with this condition."""
    found = read(cur, f"""SELECT e.* FROM app.employee e JOIN app.employer r ON r.id = e.employer_id
                          WHERE e.termination_date IS NULL AND NOT r.is_demo AND {where} ORDER BY e.id LIMIT 1""")  # fmt: skip
    assert found, where
    monkeypatch.setattr(HrApplication, "employee", lambda self, *hours: found[0])
    return found[0]


COVERED = (
    "e.id IN (SELECT employee_id FROM app.benefit WHERE status = 'ACTIVE' AND benefit_type = 'MAJOR_MEDICAL')"
)


def test_leaving_ends_the_coverage_with_the_month(cur, monkeypatch):
    app = HrApplication(cur, 1, NEW_YEAR)
    app.night()
    person = somebody(cur, monkeypatch, COVERED)
    app.leaves()
    after = read(cur, "SELECT * FROM app.employee WHERE id = ?", person["id"])[0]
    assert after["eligible_until"] == "2027-01-31"  # the last day is between 4 and 18 January
    periods = read(
        cur,
        "SELECT * FROM app.onboarding_period WHERE employee_id = ? AND effective_from = '2027-01-01'",
        person["id"],
    )
    assert [p["effective_until"] for p in periods] == ["2027-01-31"]
    assert not any(p["is_active"] for p in periods)
    # The plan runs to the end of the month and ends in the first night after it.
    assert read(
        cur,
        "SELECT status FROM app.benefit WHERE period_id = ? AND benefit_type = 'MAJOR_MEDICAL'",
        periods[0]["id"],
    ) == [{"status": "ACTIVE"}]
    HrApplication(cur, 1, datetime(2027, 2, 1, 9, tzinfo=timezone.utc)).night()
    assert read(
        cur,
        "SELECT status FROM app.benefit WHERE period_id = ? AND benefit_type = 'MAJOR_MEDICAL'",
        periods[0]["id"],
    ) == [{"status": "ENDED"}]


def test_leaving_cancels_a_plan_that_has_not_started(cur, monkeypatch):
    before_new_year = datetime(2026, 12, 16, 15, tzinfo=timezone.utc)
    next_year = """e.id IN (SELECT b.employee_id FROM app.benefit b JOIN app.onboarding_period p ON p.id = b.period_id
                            WHERE b.status = 'ENROLLMENT_CONFIRMED' AND p.effective_from = '2027-01-01')"""
    person = somebody(cur, monkeypatch, next_year)
    HrApplication(cur, 1, before_new_year).leaves()  # the last day is 30 December at the latest
    period = read(
        cur,
        "SELECT * FROM app.onboarding_period WHERE employee_id = ? AND effective_from = '2027-01-01'",
        person["id"],
    )[0]
    assert period["effective_until"] == "2026-12-31"
    statuses = read(cur, """SELECT DISTINCT b.status, a.status AS application FROM app.benefit b
                            JOIN app.carrier_application a ON a.benefit_id = b.id WHERE b.period_id = ?""", period["id"])  # fmt: skip
    assert statuses in ([{"status": "ENDED", "application": "CANCELLED"}], [])
    assert (
        number(
            cur,
            "SELECT count(*) FROM app.benefit WHERE period_id = ? AND status NOT IN ('ENDED', 'IN_CART')",
            period["id"],
        )
        == 0
    )


def test_the_class_follows_the_hours(cur, monkeypatch):
    person = somebody(cur, monkeypatch, "e.class = 'Full-Time'")
    HrApplication(cur, 1, NEW_YEAR).changes_hours()
    after = read(cur, "SELECT * FROM app.employee WHERE id = ?", person["id"])[0]
    assert (after["employment_type"], after["class"]) == ("PART_TIME", "Part-Time")
    log = read(cur, "SELECT class FROM app.employee_change_log WHERE employee_id = ?", person["id"])
    assert log[-1] == {"class": "Part-Time"}


def test_as_many_go_from_part_time_to_full_time_as_back(cur):
    """Most people work full-time. If everybody had the same chance, the company would have no full-time staff in the end."""
    before = {e["id"]: e["employment_type"] for e in read(cur, "SELECT * FROM app.employee")}
    app = HrApplication(cur, 1, NEW_YEAR)
    for _ in range(60):
        app.changes_hours()
    now = {e["id"]: e["employment_type"] for e in read(cur, "SELECT * FROM app.employee")}
    changed = [key for key in now if now[key] != before[key]]
    assert 15 < sum(now[key] == "FULL_TIME" for key in changed) < 45


def promotions(cur, before):
    """Thirty possible promotions of one person, each from the same old job."""
    job = {c: before[c] for c in ("employment_type", "wage_type", "custom_class_category", "class", "salary")}
    for seed in range(30):
        app = HrApplication(cur, seed, NEW_YEAR)
        app.gets_promoted()
        yield read(cur, "SELECT * FROM app.employee WHERE id = ?", before["id"])[0]
        app.update("employee", before["id"], job)


@pytest.mark.parametrize("wage_type", ["SALARY", "HOURLY"])
def test_a_promotion_brings_a_raise_and_sometimes_another_class(cur, monkeypatch, wage_type):
    before = somebody(cur, monkeypatch, f"e.wage_type = '{wage_type}' AND e.employment_type = 'FULL_TIME'"
                                        " AND e.custom_class_category IS NOT NULL AND e.salary > 40000")  # fmt: skip
    seen = set()
    for after in promotions(cur, before):
        assert 1.075 < after["salary"] / before["salary"] < 1.185
        assert after["employment_type"] == "FULL_TIME"
        assert after["class"] == HrApplication(cur, 1, NEW_YEAR).class_for(after)
        seen.add((after["wage_type"], after["custom_class_category"]))
    if wage_type == "HOURLY":
        assert seen == {("HOURLY", "Operations"), ("SALARY", "Office")}
    else:
        assert {label for _, label in seen} >= {"Management"}
        assert {kind for kind, _ in seen} == {"SALARY"}


def test_a_salary_for_somebody_who_worked_part_time_is_that_of_a_full_time_job(cur, monkeypatch):
    before = somebody(cur, monkeypatch, "e.wage_type = 'HOURLY' AND e.employment_type = 'PART_TIME' AND e.salary > 20000")  # fmt: skip
    raises = {"PART_TIME": [], "FULL_TIME": []}
    for after in promotions(cur, before):
        assert (after["wage_type"] == "SALARY") == (after["employment_type"] == "FULL_TIME")
        raises[after["employment_type"]].append(after["salary"] / before["salary"])
    assert 1.07 < min(raises["PART_TIME"]) <= max(raises["PART_TIME"]) < 1.19
    assert 1.08 / 0.68 - 0.01 < min(raises["FULL_TIME"]) <= max(raises["FULL_TIME"]) < 1.18 / 0.45 + 0.01


def test_people_start_and_stop_on_working_days(cur, monkeypatch):
    """2 January 2027 is a Saturday. New Year's Day is a holiday."""
    colleague = somebody(cur, monkeypatch, COVERED)
    for seed in range(25):
        app = HrApplication(cur, seed, datetime(2026, 12, 30, 15, tzinfo=timezone.utc))
        app.joins()
        app.leaves()
        last = read(cur, "SELECT termination_date FROM app.employee WHERE id = ?", colleague["id"])[0]
        days = [last["termination_date"], *(r["hire_date"] for r in read(cur, "SELECT hire_date FROM app.employee WHERE hire_date >= '2026-12-30'"))]  # fmt: skip
        assert all(date.fromisoformat(d).weekday() < 5 and d != "2027-01-01" for d in days)
    assert len(days) > 20


def test_moving_into_a_class_without_an_allowance_ends_the_coverage(cur, monkeypatch):
    app = HrApplication(cur, 1, NEW_YEAR)
    app.night()
    unpaid = """e.class = 'Full-Time' AND NOT EXISTS (SELECT 1 FROM app.allowance_model_item i
                WHERE i.employer_id = e.employer_id AND i.class = 'Part-Time')"""
    person = somebody(cur, monkeypatch, f"{COVERED} AND {unpaid}")
    app.changes_hours()
    ends = read(
        cur,
        "SELECT effective_until FROM app.onboarding_period WHERE employee_id = ? AND effective_from = '2027-01-01'",
        person["id"],
    )
    assert ends == [{"effective_until": "2027-01-31"}]


def test_a_new_colleague_gets_an_invitation_after_the_waiting_period(cur, monkeypatch):
    colleague = somebody(cur, monkeypatch, f"r.waiting_period = 'SIXTY_DAYS' AND {COVERED}")
    known = {r["id"] for r in read(cur, "SELECT id FROM app.employee")}
    HrApplication(cur, 1, NEW_YEAR).joins()
    new = next(r for r in read(cur, "SELECT * FROM app.employee") if r["id"] not in known)
    assert new["employer_id"] == colleague["employer_id"]
    # Hired between 4 and 14 January; 60 days later is 5 to 15 March; so the first of April.
    assert new["eligible_from"] == "2027-04-01"
    period = read(cur, "SELECT * FROM app.onboarding_period WHERE employee_id = ?", new["id"])
    assert [(p["effective_from"], p["effective_until"], p["is_active"], p["class"]) for p in period] == [
        ("2027-04-01", "2027-12-31", True, new["class"])
    ]
    assert period[0]["allowance"] > 0
    assert "2027-01-04" < period[0]["onboarding_until"] < period[0]["effective_from"]
    event = read(
        cur, "SELECT * FROM app.qualifying_life_event WHERE onboarding_period_id = ?", period[0]["id"]
    )
    assert [(e["type"], e["occurred_on"]) for e in event] == [("ELIGIBILITY", new["hire_date"])]
    insured = read(cur, "SELECT * FROM app.insured WHERE period_id = ?", period[0]["id"])
    assert [(i["type"], i["date_of_birth"], i["zip_code"]) for i in insured] == [
        ("EMPLOYEE", new["date_of_birth"], new["zip_code"])
    ]


def test_a_move_renews_everything_that_belongs_to_the_address(cur, monkeypatch):
    person = somebody(cur, monkeypatch, "e.class = 'Home Region'")
    moved = set()
    for seed in range(60):  # enough to come back to the region where the employer is
        HrApplication(cur, seed, NEW_YEAR).moves()
        after = read(cur, "SELECT * FROM app.employee WHERE id = ?", person["id"])[0]
        definition = read(cur, """SELECT i.rating_area FROM app.class_definition_item i JOIN app.class_definition d ON d.id = i.class_definition_id
                                  WHERE d.employer_id = ? AND i.class_name = 'Home Region'""", person["employer_id"])[0]  # fmt: skip
        assert (after["class"] == "Home Region") == (after["rating_area"] == definition["rating_area"])
        assert after["address_resolved_at"].startswith("2027-01-04")
        moved.add(after["class"])
    assert moved == {"Home Region", "Other Regions"}


def play(cur, count, seed):
    app = HrApplication(cur, seed, NEW_YEAR)
    app.night()
    for _ in range(count):
        getattr(app, app.random.choices(list(ACTIONS), list(ACTIONS.values()))[0])()


def everything(cur):
    return {t: sorted(map(repr, read(cur, f'SELECT * FROM app."{t}"'))) for t in TABLES}


def test_a_busy_day_breaks_no_rule(cur, world, monkeypatch):
    """The rules the generated data must keep also hold after 400 live changes, four weeks and a night later."""
    play(cur, 400, 7)
    HrApplication(cur, 1, datetime(2027, 2, 1, 9, tzinfo=timezone.utc)).night()
    for table in TABLES:
        monkeypatch.setitem(
            world.store.current,
            table,
            {tuple(r[k] for k in PRIMARY_KEYS[table]): r for r in read(cur, f'SELECT * FROM app."{table}"')},
        )
    broken = {
        rule.__name__: rule(world)
        for rule in (rules.two_plans_on_one_day, rules.covered_after_leaving, rules.eligible_after_leaving, rules.still_in_progress_for_leavers,
                     rules.opened_after_the_start, rules.hired_too_young, rules.impossible_pregnancies, rules.waited_too_long)
    }  # fmt: skip
    assert set(broken.values()) == {0}, broken
    at_work = read(cur, "SELECT * FROM app.employee WHERE termination_date IS NULL")
    assert any(e["hire_date"] >= "2027-01-04" for e in at_work)
    assert all(e["salary"] >= LEAST[e["state"], e["employment_type"]] for e in at_work)


def test_a_seed_repeats_a_run(world):
    first, second = copy_of(world), copy_of(world)
    play(first, 60, 11)
    play(second, 60, 11)
    assert everything(first) == everything(second)


def test_a_second_run_with_the_same_seed_makes_other_people(cur):
    play(cur, 60, 11)
    play(cur, 60, 11)  # the same IDs again would be refused by the application
    ids = [r["id"] for r in read(cur, 'SELECT id FROM app."user"')]
    assert len(ids) == len(set(ids))


# ------------------------------------------------------------------ small rules
def item(name, employment_type=None, wage_type=None, state=None, rating_area=None, label=None):
    return {
        "class_name": name,
        "employment_type": employment_type,
        "wage_type": wage_type,
        "state": state,
        "rating_area": rating_area,
        "custom_class_category": label,
    }


PERSON = {
    "employment_type": "FULL_TIME",
    "wage_type": "HOURLY",
    "state": "AZ",
    "rating_area": "AZ-02",
    "custom_class_category": "Operations",
    "class": "Old Class",
}


@pytest.mark.parametrize(
    ("definitions", "expected"),
    [
        ([item("All Employees")], "All Employees"),
        ([item("Salaried", wage_type="SALARY"), item("Hourly", wage_type="HOURLY")], "Hourly"),
        ([item("Other Regions"), item("Home Region", state="AZ", rating_area="AZ-02")], "Home Region"),
        ([item("Other Regions"), item("Home Region", state="AZ", rating_area="AZ-05")], "Other Regions"),
        (
            [item("Office Staff", label="Office"), item("Operations Staff", label="Operations")],
            "Operations Staff",
        ),
        ([], "Old Class"),  # an employer without definitions: leave it
    ],
)
def test_the_strictest_class_that_fits(definitions, expected):
    assert class_of(PERSON, definitions) == expected


@pytest.mark.parametrize(
    ("hired", "waiting", "employer_starts", "expected"),
    [
        (date(2027, 1, 4), "NONE", "2026-01-01", date(2027, 2, 1)),
        (date(2027, 1, 4), "THIRTY_DAYS", "2026-01-01", date(2027, 3, 1)),  # 3 February
        (date(2027, 1, 30), "SIXTY_DAYS", "2026-01-01", date(2027, 4, 1)),  # 31 March
        (
            date(2027, 1, 31),
            "SIXTY_DAYS",
            "2026-01-01",
            date(2027, 5, 1),
        ),  # 1 April, and 1 May is exactly 90 days
        (date(2027, 5, 2), "SIXTY_DAYS", "2026-01-01", date(2027, 7, 1)),  # 1 July; 1 August would be 91 days
        # 4 April. The first of May would be 117 days, so the coverage starts before the 90 days are over.
        (date(2027, 1, 4), "NINETY_DAYS", "2026-01-01", date(2027, 4, 1)),
        (date(2026, 11, 2), "NONE", "2027-02-01", date(2027, 2, 1)),  # the employer itself starts later
    ],
)
def test_the_first_eligible_day(hired, waiting, employer_starts, expected):
    assert first_eligible_day(hired, WAITING_DAYS[waiting], date.fromisoformat(employer_starts)) == expected


def test_what_kind_of_family():
    partner, child = {"type": "SPOUSE_OR_DOMESTIC_PARTNER"}, {"type": "CHILD_OR_OTHER_DEPENDENT"}
    assert [family_unit(h) for h in ([], [partner], [child, child], [partner, child])] == [
        "EMPLOYEE_ONLY",
        "EMPLOYEE_SPOUSE",
        "EMPLOYEE_CHILD",
        "FAMILY",
    ]
