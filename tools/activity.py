"""Plays the HR application on an ordinary day: people move, get raises, join and leave.

    python -m tools.activity 300
    python -m tools.activity 300 --seed 7     the same choices again, on the same data

First comes the night before, in which the application closes windows, moves applications on, and starts and ends plans
by itself. Every action is a normal transaction in the HR database, so it travels through change capture like any other
change. Like the real application, it also writes its own change log. Nothing here knows about the pipelines.

What it doesn't do: choose a plan for somebody, or a new plan for a family whose child turns 26. Both need a price, and
the HR database has no price list. A guess would differ by cents from the vendor's price, which the reports compare.
"""

from __future__ import annotations

import argparse
import logging
import random
import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import psycopg2.extensions
import psycopg2.extras
from faker import Faker

from src.utils import settings
from tools.data_generator.people import age_on, end_of_month, first_eligible_day, first_of_next_month
from tools.data_generator.reference_lists import PART_TIME_SHARE, PROMOTION, WAITING_DAYS, lowest_pay
from tools.data_generator.settings import working_day

log = logging.getLogger("activity")
Row = dict[str, Any]
Cursor = psycopg2.extensions.cursor

# Fields that belong to an address and change together.
PLACE = ("zip_code", "fips_code", "rating_area", "state", "locality", "latitude", "longitude", "county_resolution_source", "geocoded_fips_code")  # fmt: skip
LOGGED = ("fips_code", "county_resolution_source", "zip_code", "state", "rating_area", "wage_type", "employment_type", "class", "custom_class_category")  # fmt: skip

# What a class of employees can depend on. An empty field in the definition means: any.
CONDITIONS = ("employment_type", "wage_type", "state", "rating_area", "custom_class_category")
CONFIRMED = ("ENROLLMENT_CONFIRMED", "ACTIVE")
# An application is sent to the insurer a few days after the choice, and confirmed within two weeks of it.
NOT_SENT, DAYS_UNTIL_SENT = ("READY_TO_APPLY", "AWAITING_EMPLOYEE", "AWAITING_MEDICAL"), 5
NOT_CONFIRMED, DAYS_UNTIL_CONFIRMED = ("CARRIER_APPLICATION_SENT", "AWAITING_PAYMENT"), 14

# What the application does by itself at night, after the applications have moved on. All of it compares dates, so it
# doesn't matter how many nights were missed.
NIGHT = {
    "election windows closed": """
        UPDATE app.onboarding_period AS p SET is_active = false, updated_at = now()
        WHERE p.is_active AND p.onboarding_until < %(today)s""",
    "plans started": """
        UPDATE app.benefit AS b SET status = 'ACTIVE', updated_at = now()
        FROM app.onboarding_period AS p
        WHERE p.id = b.period_id AND b.status = 'ENROLLMENT_CONFIRMED'
          AND p.effective_from <= %(today)s AND p.effective_until >= %(today)s""",
    "first premiums paid": """
        UPDATE app.carrier_application AS a
        SET payment_status = 'PAID', payment_status_updated_date = %(today)s, updated_at = now()
        FROM app.benefit AS b
        WHERE b.id = a.benefit_id AND b.status = 'ACTIVE' AND a.payment_status = 'PAID_BINDER'""",
    "policies ended": """
        UPDATE app.carrier_application AS a
        SET status = 'TERMINATED', policy_status = 'TERMINATED', payment_status = 'TERMINATED', terminated_at = now(),
            policy_status_updated_date = %(today)s, payment_status_updated_date = %(today)s, updated_at = now()
        FROM app.benefit AS b, app.onboarding_period AS p
        WHERE b.id = a.benefit_id AND p.id = b.period_id AND p.effective_until < %(today)s
          AND b.status IN ('ENROLLMENT_CONFIRMED', 'ACTIVE')""",
    "plans ended": """
        UPDATE app.benefit AS b SET status = 'ENDED', updated_at = now()
        FROM app.onboarding_period AS p
        WHERE p.id = b.period_id AND p.effective_until < %(today)s
          AND b.status IN ('ENROLLMENT_CONFIRMED', 'ACTIVE')""",
}  # the order matters: a policy looks at the status its plan had


def class_of(person: Row, definitions: list[Row]) -> str:
    """The class that fits somebody's work and address. The strictest one wins: "Home Region" before "Other Regions"."""
    fitting = [d for d in definitions if all(d[c] in (None, person[c]) for c in CONDITIONS)]
    if not fitting:
        return person["class"]
    return max(fitting, key=lambda d: sum(d[c] is not None for c in CONDITIONS))["class_name"]


def family_unit(household: list[Row]) -> str:
    kinds = {member["type"] for member in household}
    partner, children = "SPOUSE_OR_DOMESTIC_PARTNER" in kinds, "CHILD_OR_OTHER_DEPENDENT" in kinds
    if partner:
        return "FAMILY" if children else "EMPLOYEE_SPOUSE"
    return "EMPLOYEE_CHILD" if children else "EMPLOYEE_ONLY"


class HrApplication:
    def __init__(self, cur: Cursor, seed: int | None = None, now: datetime | None = None) -> None:
        self.cur = cur
        self.now = now or datetime.now(timezone.utc)
        self.today = self.now.astimezone(ZoneInfo(settings.BUSINESS_TIME_ZONE)).date()
        self.random = random.Random(None if seed is None else f"{seed} {self._rows_so_far()}")
        self.fake = Faker("en_US")
        self.fake.seed_instance(self.random.randrange(10**9))

    def _rows_so_far(self) -> int:
        """Part of the seed: a second run with one seed must not make the same IDs again."""
        found = self.one(
            'SELECT (SELECT count(*) FROM app."user") + (SELECT count(*) FROM app.employee_change_log) AS n'
        )
        assert found is not None
        return int(found["n"])

    # ------------------------------------------------------------------ small helpers
    def uuid(self) -> str:
        return str(uuid.UUID(int=self.random.getrandbits(128), version=4))

    def pick(self, columns: str, source: str, params: tuple[Any, ...] = ()) -> Row | None:
        """One row by our own dice, not the database's, so that a seed repeats a run. The first column must be a key."""
        found = self.one(f"SELECT count(*) AS n {source}", params)
        if not found or not found["n"]:
            return None
        place = self.random.randrange(found["n"])
        return self.one(f"SELECT {columns} {source} ORDER BY 1 LIMIT 1 OFFSET %s", (*params, place))

    def many(self, sql: str, params: Any = None) -> list[Row]:
        self.cur.execute(sql, params)
        return [dict(row) for row in self.cur.fetchall()]

    def one(self, sql: str, params: Any = None) -> Row | None:
        self.cur.execute(sql, params)
        found = self.cur.fetchone()
        return dict(found) if found else None

    def insert(self, table: str, values: Row) -> None:
        names = ", ".join(f'"{c}"' for c in values)
        self.cur.execute(
            f'INSERT INTO app."{table}" ({names}) VALUES ({", ".join(["%s"] * len(values))})',
            list(values.values()),
        )

    def update(self, table: str, key: str, values: Row) -> None:
        sets = ", ".join(f'"{c}" = %s' for c in values)
        self.cur.execute(
            f'UPDATE app."{table}" SET {sets}{", " if sets else ""}updated_at = now() WHERE id = %s',
            [*values.values(), key],
        )

    def employee(self, hours: tuple[str, ...] = ("FULL_TIME", "PART_TIME")) -> Row:
        """Somebody who works here today."""
        found = self.pick(
            "e.*",
            f"""FROM app.employee e JOIN app.employer r ON r.id = e.employer_id
                WHERE e.termination_date IS NULL AND NOT r.is_demo AND e.employment_type IN ({", ".join(["%s"] * len(hours))})""",
            hours,
        )
        assert found is not None
        return found

    def home(self, state: str) -> Row:
        """A new street address in a real place where others already live, so ZIP, county and area fit together."""
        place = self.pick(
            f"id, {', '.join(PLACE)}",
            "FROM app.employee WHERE state = %s AND fips_code IS NOT NULL",
            (state,),
        )
        assert place is not None
        del place["id"]
        number, street = str(self.random.randint(100, 9999)), self.fake.street_name()
        address = f"{number} {street}, {place['locality']}, {place['state']} {place['zip_code']}"
        return {**place, "street_number": number, "street_name": street, "subpremise": None, "address": address,
                "mailing_address": address, "address_resolved_at": self.now}  # fmt: skip

    def save(self, person: Row, changes: Row) -> None:
        """Saves an employee and, as the application does, writes to its change log when the place or job changed."""
        self.update("employee", person["id"], changes)
        if any(person[c] != changes.get(c, person[c]) for c in LOGGED):
            self.write_log({**person, **changes})

    def write_log(self, person: Row) -> None:
        self.cur.execute("SELECT now() AS now")  # the moment of this transaction, as in updated_at
        moment = self.cur.fetchone()["now"]
        self.insert(
            "employee_change_log",
            {"id": self.uuid(), "employee_id": person["id"], "employer_id": person["employer_id"],
             "residential_address": person["address"], "event_timestamp": moment, **{c: person[c] for c in LOGGED}},
        )  # fmt: skip

    def pay(self, amount: float, person: Row) -> float:
        """In whole hundreds, and never below the minimum wage."""
        return float(
            max(
                round(amount / 100) * 100,
                lowest_pay(person["state"], person["employment_type"], self.today.year),
            )
        )

    def class_for(self, person: Row) -> str:
        """By the definitions of this year, or of the first year of an employer that starts later."""
        definitions = self.many(
            """SELECT d.year, i.* FROM app.class_definition_item i JOIN app.class_definition d ON d.id = i.class_definition_id
               WHERE d.employer_id = %s ORDER BY d.year, i.class_name""",
            (person["employer_id"],),
        )
        years = {d["year"] for d in definitions}
        year = max((y for y in years if y <= self.today.year), default=min(years, default=None))
        return class_of(person, [d for d in definitions if d["year"] == year])

    # ------------------------------------------------------------------ the night
    def night(self) -> Counter[str]:
        done: Counter[str] = Counter()
        done["raises to the minimum wage"] = self.pay_the_minimum_wage()
        done["plans sent to the insurer"] = self.send_applications()
        done["plans confirmed"] = self.confirm_plans()
        for name, sql in NIGHT.items():
            self.cur.execute(sql, {"today": str(self.today)})
            done[name] = self.cur.rowcount
        return done

    def pay_the_minimum_wage(self) -> int:
        """In some states it goes up with the new year. Who has given notice is still paid until the last day."""
        raises = 0
        for job in self.many("SELECT DISTINCT state, employment_type FROM app.employee ORDER BY 1, 2"):
            least = lowest_pay(job["state"], job["employment_type"], self.today.year)
            self.cur.execute(
                """UPDATE app.employee SET salary = %s, updated_at = now()
                   WHERE state = %s AND employment_type = %s AND salary < %s
                     AND (termination_date IS NULL OR termination_date >= %s)""",
                (least, job["state"], job["employment_type"], least, str(self.today)),
            )
            raises += self.cur.rowcount
        return raises

    def waiting(self, statuses: tuple[str, ...], days: int) -> list[Row]:
        """Plans with one of these statuses, chosen at least so many days ago, with the agent who looks after them."""
        return self.many(
            f"""SELECT b.*, a.first_name AS agent_first_name, a.last_name AS agent_last_name
                FROM app.benefit b LEFT JOIN app.agent a ON a.id = b.enrollment_agent_id
                WHERE b.status IN ({", ".join(["%s"] * len(statuses))}) AND b.submitted_at <= %s ORDER BY b.id""",
            (*statuses, self.now - timedelta(days=days)),
        )

    def send_applications(self) -> int:
        plans = self.waiting(NOT_SENT, DAYS_UNTIL_SENT)
        for plan in plans:
            self.update("benefit", plan["id"], {
                "status": "CARRIER_APPLICATION_SENT", "application_sent_at": self.now, "application_submission_method": "ENROLL_CONNECT",
                "application_sent_by_first_name": plan["agent_first_name"], "application_sent_by_last_name": plan["agent_last_name"],
            })  # fmt: skip
            if plan["status"] == "AWAITING_EMPLOYEE":  # the tag says what the employee still had to do
                self.update("onboarding_period", plan["period_id"], {"enrollment_tags": "{}"})
            if plan["benefit_type"] == "MAJOR_MEDICAL":  # dental and vision go along with it
                self.insert("carrier_application", {
                    "id": self.uuid(), "benefit_id": plan["id"], "employer_id": plan["employer_id"], "employee_id": plan["employee_id"],
                    "provider": "ENROLL_CONNECT", "application_id": f"APP-{self.uuid()[:13]}", "is_synced_with_benefit": True,
                    "status": "PENDING_EFFECTUATION", "policy_status": "PENDING_EFFECTUATION", "policy_status_updated_date": str(self.today),
                    "payment_status": "UNPAID_BINDER", "payment_status_updated_date": str(self.today), "autopay_indicator": False,
                    "submitted_at": self.now,
                })  # fmt: skip
        return len(plans)

    def confirm_plans(self) -> int:
        plans = self.waiting(NOT_CONFIRMED, DAYS_UNTIL_CONFIRMED)
        for plan in plans:
            member = f"{self.random.choice('ABCDEHKM')}{self.random.randint(100_000_000, 999_999_999)}"
            self.update("benefit", plan["id"], {
                "status": "ENROLLMENT_CONFIRMED", "enrollment_confirmed_at": self.now, "member_id": member,
                "confirmed_by_first_name": plan["agent_first_name"], "confirmed_by_last_name": plan["agent_last_name"],
                "initial_premium_payment_status": "COMPLETED_BY_EMPLOYEE", "auto_pay_status": "NOT_SET_UP_BY_EMPLOYEE",
                "is_carrier_special_requests_confirmed": True,
            })  # fmt: skip
            self.cur.execute(
                """UPDATE app.carrier_application
                   SET status = 'EFFECTUATED', policy_status = 'EFFECTUATED', policy_id = %s, issuer_member_id = %s,
                       payment_status = 'PAID_BINDER', policy_status_updated_date = %s, payment_status_updated_date = %s,
                       effectuated_at = %s, is_synced_with_benefit = true, updated_at = now()
                   WHERE benefit_id = %s""",
                (f"POL{self.random.randint(10**8, 10**9 - 1)}", member, str(self.today), str(self.today), self.now, plan["id"]),
            )  # fmt: skip
        return len(plans)

    # ------------------------------------------------------------------ enrollments
    def allowance(self, person: Row, effective: date, unit: str = "EMPLOYEE_ONLY") -> int | None:
        """Dollars a month. None: the employer pays nothing for this class."""
        found = self.one(
            """SELECT i.stipend FROM app.allowance_model_item i JOIN app.allowance_model m ON m.id = i.allowance_model_id
               WHERE m.employer_id = %s AND m.year = %s AND i."class" = %s AND i.family_unit = %s
                 AND %s BETWEEN i.age_from AND i.age_to""",
            (person["employer_id"], effective.year, person["class"], unit,
             age_on(date.fromisoformat(person["date_of_birth"]), effective)),
        )  # fmt: skip
        return found["stipend"] if found else None

    def open_window(self, person: Row, occurred: date) -> None:
        """A window of their own, for people who become eligible when the yearly one is closed."""
        earliest = max(date.fromisoformat(person["eligible_from"]), first_of_next_month(self.today))
        plan_year = self.one(
            """SELECT * FROM app.open_enrollment_period
               WHERE employer_id = %s AND effective_until >= %s AND onboarding_from <= %s ORDER BY effective_from LIMIT 1""",
            (person["employer_id"], str(earliest), str(self.today)),
        )
        if plan_year is None:
            return  # the employer hasn't opened that year yet
        effective = max(earliest, date.fromisoformat(plan_year["effective_from"]))
        invited = self.one(
            """SELECT id FROM app.onboarding_period
               WHERE employee_id = %s AND enrollment_period_id = %s AND effective_until >= %s LIMIT 1""",
            (person["id"], plan_year["id"], str(effective)),
        )
        family = [
            d
            for d in self.many(
                "SELECT * FROM app.dependent WHERE employee_id = %s ORDER BY id", (person["id"],)
            )
            if d["sub_type"] != "CHILD" or age_on(date.fromisoformat(d["date_of_birth"]), effective) < 26
        ]
        allowance = self.allowance(person, effective, family_unit(family))
        # Everybody gets some time, but the choice must be made in time for a start in the same year.
        days = min(max(12, (effective - self.today).days - 3), 45)
        closes = min(self.today + timedelta(days=days), date(effective.year, 11, 29))
        if invited or allowance is None or closes <= self.today:
            return
        period, team = self.uuid(), self.one(
            """SELECT enrollment_team_id FROM app.onboarding_period
               WHERE employer_id = %s AND enrollment_team_id IS NOT NULL ORDER BY id LIMIT 1""",
            (person["employer_id"],),
        )  # fmt: skip
        owner = {"employee_id": person["id"], "employer_id": person["employer_id"]}
        self.insert("onboarding_period", {
            "id": period, **owner, "type": "SHOPPING", "enrollment_period_id": plan_year["id"], "is_active": True,
            "onboarding_from": str(self.today), "onboarding_until": str(closes), "effective_from": str(effective),
            "effective_until": plan_year["effective_until"], "allowance": allowance, "is_special_enrollment": True,
            "is_waived": False, "class": person["class"], "enrollment_team_id": team["enrollment_team_id"] if team else None,
        })  # fmt: skip
        self.insert("qualifying_life_event", {"id": self.uuid(), **owner, "type": "ELIGIBILITY", "onboarding_period_id": period,
                                              "occurred_on": str(occurred)})  # fmt: skip
        for member in (person, *family):
            self.insert("insured", {"id": self.uuid(), **owner, "period_id": period, **self.insured(member)})

    def insured(self, member: Row) -> Row:
        """The employee or a family member, as they are on the day of the invitation."""
        same = ("first_name", "last_name", "date_of_birth", "gender", "ssn", "citizenship_status", "address_resolved_at",
                "street_number", "street_name", "subpremise", *PLACE)  # fmt: skip
        row = {c: member[c] for c in same}
        row |= {"is_smoker": bool(member["is_smoker"]), "is_pregnant": bool(member["is_pregnant"])}
        if "sub_type" in member:
            return {**row, "type": member["type"], "subtype": member["sub_type"], "dependent_id": member["id"],
                    "is_disabled": member["is_disabled"], "residential_address": member["residential_address"]}  # fmt: skip
        work = (
            "employment_type",
            "wage_type",
            "mailing_address",
            "personal_email",
            "custom_class_category",
            "marital_status",
        )
        return {**row, "type": "EMPLOYEE", "is_disabled": False, "residential_address": member["address"],
                "company_email": member["email"], "phone_number": member["phone"], **{c: member[c] for c in work}}  # fmt: skip

    def end_coverage(self, person: Row, until: date) -> None:
        """A running plan gets a last day. A plan that hasn't started or isn't confirmed is cancelled: it ends the day
        before it would have started."""
        periods = self.many(
            """SELECT id, effective_from, effective_until FROM app.onboarding_period
               WHERE employee_id = %s AND effective_until >= %s AND effective_until >= effective_from ORDER BY id""",
            (person["id"], str(until)),
        )
        for period in periods:
            plans = self.many(
                "SELECT id, status FROM app.benefit WHERE period_id = %s AND status NOT IN ('IN_CART', 'ENDED') ORDER BY id",
                (period["id"],),
            )
            last_day, unconfirmed = until, plans and not any(b["status"] in CONFIRMED for b in plans)
            if unconfirmed or period["effective_from"] > str(until):
                last_day = date.fromisoformat(period["effective_from"]) - timedelta(days=1)
                for plan in plans:
                    self.cancel(plan)
            self.update(
                "onboarding_period", period["id"], {"is_active": False, "effective_until": str(last_day)}
            )

    def cancel(self, plan: Row) -> None:
        self.update("benefit", plan["id"], {"status": "ENDED"})
        self.cur.execute(
            """UPDATE app.carrier_application SET status = 'CANCELLED', policy_status = 'CANCELLED', payment_status = 'CANCELLED',
                   policy_status_updated_date = %s, payment_status_updated_date = %s, updated_at = now()
               WHERE benefit_id = %s""",
            (str(self.today), str(self.today), plan["id"]),
        )

    # ------------------------------------------------------------------ what happens on a day
    def gets_a_raise(self) -> None:
        person = self.employee()
        factor = 1 + max(0.005, self.random.gauss(0.034, 0.012))
        self.save(person, {"salary": self.pay((person["salary"] or 50_000) * factor, person)})

    def moves(self) -> None:
        person = self.employee()
        home = self.home(person["state"])
        self.save(person, {**home, "class": self.class_for({**person, **home})})

    def changes_phone(self) -> None:
        person = self.employee()
        phone = f"{(person['phone'] or '602')[:3]}-555-01{self.random.randint(0, 99):02d}"
        self.save(person, {"phone": phone})
        self.update("user", person["user_id"], {"phone_number": phone})

    def changes_hours(self) -> None:
        """As many go from full-time to part-time as back."""
        before = self.employee((self.random.choice(("FULL_TIME", "PART_TIME")),))
        share = self.random.uniform(*PART_TIME_SHARE)
        if before["employment_type"] == "FULL_TIME":
            self.new_job(before, {"employment_type": "PART_TIME"}, share)
        else:
            self.new_job(before, {"employment_type": "FULL_TIME"}, 1 / share)

    def gets_promoted(self) -> None:
        """A better job in the same company. For many who are paid by the hour that means a salary, and full-time work."""
        before, factor = self.employee(), self.random.uniform(*PROMOTION)
        label, job = before["custom_class_category"], {}
        if before["wage_type"] == "HOURLY" and self.random.random() < 0.45:
            job = {
                "wage_type": "SALARY",
                "employment_type": "FULL_TIME",
                "custom_class_category": label and "Office",
            }
            if before["employment_type"] == "PART_TIME":
                factor /= self.random.uniform(*PART_TIME_SHARE)
        elif label == "Office" and self.random.random() < 0.6:
            job = {"custom_class_category": "Management"}
        self.new_job(before, job, factor)

    def new_job(self, before: Row, job: Row, factor: float) -> None:
        """Another job can mean another class, and some classes have no allowance."""
        after = {**before, **job}
        after["salary"] = self.pay((before["salary"] or 50_000) * factor, after)
        after["class"] = self.class_for(after)
        self.save(before, {c: after[c] for c in (*job, "salary", "class")})
        day = max(self.today, date.fromisoformat(before["eligible_from"]))
        had, has = self.allowance(before, day), self.allowance(after, day)
        if had is not None and has is None:
            self.end_coverage(after, end_of_month(self.today))
        elif had is None and has is not None:
            self.open_window(after, self.today)

    def leaves(self) -> None:
        """Coverage ends with the month of the last day. Before the first eligible day that means: never eligible."""
        person, today = self.employee(), self.today
        last_day = working_day(today + timedelta(days=self.random.randint(0, 14)))
        until = end_of_month(last_day)
        self.save(person, {"termination_date": str(last_day), "termination_report_date": str(today), "eligible_until": str(until)})  # fmt: skip
        self.end_coverage(person, until)

    def joins(self) -> None:
        """A new colleague of somebody who already works there, in the same kind of job. The invitation to choose a plan
        comes with it."""
        colleague, today = self.employee(), self.today
        gender = self.random.choice(("MALE", "FEMALE"))
        first = self.fake.first_name_male() if gender == "MALE" else self.fake.first_name_female()
        last, key, user = self.fake.last_name(), self.uuid(), self.uuid()
        domain = colleague["email"].split("@")[1]
        name = "".join(c for c in f"{first}.{last}".lower() if c.isalpha() or c == ".")
        email = f"{name}.{key[:4]}@{domain}"
        phone = f"{(colleague['phone'] or '602')[:3]}-555-01{self.random.randint(0, 99):02d}"
        account = self.one('SELECT * FROM app."user" WHERE id = %s', (colleague["user_id"],))
        assert account is not None
        personal = {"id": user, "email": email, "first_name": first, "last_name": last, "phone_number": phone}
        self.insert(
            "user",
            {**{k: v for k, v in account.items() if k not in ("created_at", "updated_at")}, **personal},
        )
        employer = self.one(
            """SELECT waiting_period, (SELECT min(o.effective_from) FROM app.open_enrollment_period o WHERE o.employer_id = r.id) AS starts
               FROM app.employer r WHERE r.id = %s""",
            (colleague["employer_id"],),
        )
        assert employer is not None
        starts = working_day(today + timedelta(days=self.random.randint(0, 10)))
        employer_starts = date.fromisoformat(employer["starts"] or str(starts))
        eligible = first_eligible_day(
            starts, WAITING_DAYS[employer["waiting_period"] or "NONE"], employer_starts
        )
        person = {
            **{k: v for k, v in colleague.items() if k not in ("created_at", "updated_at")},
            **self.home(colleague["state"]),
            "id": key, "user_id": user, "first_name": first, "last_name": last, "email": email, "phone": phone,
            "gender": gender, "date_of_birth": str(today - timedelta(days=self.random.randint(20 * 365, 60 * 365))),
            "ssn": f"666-{self.random.randint(1, 99):02d}-{self.random.randint(1, 9999):04d}",
            "id_from_employer": str(self.random.randint(20_000, 99_999)), "hire_date": str(starts),
            "eligible_from": str(eligible), "eligible_until": None, "termination_date": None,
            "termination_report_date": None, "personal_email": None, "is_pregnant": False,
            "is_smoker": self.random.random() < 0.11, "marital_status": self.random.choice(("SINGLE", "MARRIED")),
        }  # fmt: skip
        person["salary"] = self.pay(colleague["salary"] or 50_000, person)
        person["class"] = self.class_for(person)
        self.insert("employee", person)
        self.write_log(person)
        self.open_window(person, starts)

    def saves_without_changing(self) -> None:
        """Opens the profile page and presses Save. This must not become a new version."""
        self.update("employee", self.employee()["id"], {})

    def adds_and_removes_a_dependent(self) -> None:
        """A mistake that is corrected later the same day: gives a real delete."""
        mistake = self.pick(
            "d.*",
            "FROM app.dependent d WHERE NOT EXISTS (SELECT 1 FROM app.insured i WHERE i.dependent_id = d.id)",
        )
        if mistake:
            copy = {k: v for k, v in mistake.items() if k not in ("created_at", "updated_at")}
            copy["id"] = self.uuid()
            self.insert("dependent", copy)
            self.cur.connection.commit()
            self.cur.execute("DELETE FROM app.dependent WHERE id = %s", (copy["id"],))


# How often each thing happens, out of 100.
ACTIONS = {
    "gets_a_raise": 29,
    "gets_promoted": 4,
    "moves": 20,
    "changes_phone": 15,
    "changes_hours": 5,
    "joins": 9,
    "leaves": 8,
    "saves_without_changing": 6,
    "adds_and_removes_a_dependent": 4,
}


def play(count: int, seed: int | None = None) -> Counter[str]:
    conn = psycopg2.connect(**settings.source_db("hr_admin").connect_args())
    done: Counter[str] = Counter()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            app = HrApplication(cur, seed)
            for name, rows in app.night().items():
                log.info("%5d  %s in the night", rows, name)
            conn.commit()
            for _ in range(count):
                action = app.random.choices(list(ACTIONS), list(ACTIONS.values()))[0]
                getattr(app, action)()
                conn.commit()
                done[action] += 1
    finally:
        conn.close()
    return done


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("count", type=int, nargs="?", default=300)
    parser.add_argument("--seed", type=int)
    args = parser.parse_args()
    for name, times in play(args.count, args.seed).most_common():
        log.info("%4d  %s", times, name.replace("_", " "))
