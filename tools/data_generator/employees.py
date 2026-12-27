"""Employees: hired, paid, moved, promoted, married, on leave, and gone."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import numpy as np

from tools.data_generator.employers import Employer, Employers
from tools.data_generator.geography import Geography
from tools.data_generator.people import (
    Home,
    People,
    Person,
    age_on,
    end_of_month,
    first_eligible_day,
    first_of_next_month,
)
from tools.data_generator.reference_lists import HOURS_A_YEAR, PART_TIME_SHARE, PROMOTION, lowest_pay
from tools.data_generator.settings import MARITAL_STATUS_ADDED, Random, Settings, working_day
from tools.data_generator.store import Row, Store

if TYPE_CHECKING:
    from tools.data_generator.enrollment import Enrollments

# Columns the application copies to its own change log whenever one of them changes.
LOGGED = ("fips_code", "county_resolution_source", "zip_code", "state", "rating_area", "wage_type", "employment_type", "class", "custom_class_category")  # fmt: skip

# The law counts everybody with 30 hours a week or more as one, and of the others 120 hours a month (26 CFR 54.4980H-2).
FULL_TIME_BY_LAW = 120 * 12


@dataclass
class Worker:
    row: Row
    user: Row
    person: Person
    employer: Employer
    home: Home
    family: list[Person]
    risk_tolerance: str
    hired: date
    left: date | None = None
    enrollments: list[Any] = field(default_factory=list)
    last_plan: str | None = None

    @property
    def id(self) -> str:
        return self.row["id"]


class Employees:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        geography: Geography,
        people: People,
        employers: Employers,
        rng: Random,
    ) -> None:
        self.settings = settings
        self.store = store
        self.geography = geography
        self.people = people
        self.employers = employers
        self.rng = rng
        self.enrollments: Enrollments  # set by the simulation
        self.all: list[Worker] = []
        self.by_employer: dict[str, list[Worker]] = {}

    # ------------------------------------------------------------------ joining
    def staff(self, employer: Employer) -> None:
        """Put the first import and all later hires of one employer on the calendar."""
        rng, store = self.rng, self.store
        imported = store.now + timedelta(days=rng.integer(3, 7))
        months_left = max(0.0, (self.settings.end - imported).days / 30.4)
        share_later = min(0.45, employer.industry.turnover * months_left / 12 * 1.02 + 0.03)
        later = 0 if employer.is_demo else int(rng.np.binomial(employer.size, share_later))
        later = min(later, employer.size - 1)  # however small the company is, somebody works there already
        store.schedule(rng.office_time(imported.date()), self._import, employer, employer.size - later)
        last_day = self.settings.end_date - timedelta(days=9)
        for _ in range(later):
            day = rng.day_between(imported.date() + timedelta(days=7), last_day)
            if day.month in (1, 5, 6, 9) or rng.chance(0.75):  # hiring has seasons
                store.schedule(rng.office_time(day), self.hire, employer, day)
            else:
                store.schedule(rng.office_time(rng.day_between(day, last_day)), self.hire, employer, None)

    def _import(self, employer: Employer, count: int) -> None:
        today = self.store.today
        for _ in range(count):
            years = 99.0
            while years > 28:  # draw again, or many would have started on the same day 28 years ago
                years = float(self.rng.np.exponential(1 / max(employer.industry.turnover, 0.08) * 0.9))
            self.hire(employer, today - timedelta(days=30 + int(years * 365)))
        # Who left earlier was never entered, so today's staff says most about the year before.
        self._decide_who_is_large(employer, [self._hours(employer)])

    def hire(self, employer: Employer, hired: date | None) -> Worker:
        rng, store, people = self.rng, self.store, self.people
        today = store.today
        industry = employer.industry
        born = people.working_age(today)
        hired = self._first_day(employer, born, hired or today)
        person = people.person(born, today)
        remote = rng.chance(0.07)
        place = (
            people.place_in(rng.pick(self.settings.states)) if remote else people.place_near(employer.centre)
        )
        home = people.home(place, store.now)
        wage_type = "HOURLY" if rng.chance(industry.hourly) else "SALARY"
        employment_type = (
            "PART_TIME"
            if rng.chance(industry.part_time * (1.25 if wage_type == "HOURLY" else 0.4))
            else "FULL_TIME"
        )
        salary = self._salary(employer, person, wage_type, employment_type, place.state)
        label = self.employers.label(employer, wage_type)
        user = self.employers.user(employer.id, employer.domain, person.first_name, person.last_name, status="PENDING_INVITATION",
                                   phone_number=people.phone(place.state))  # fmt: skip
        eligible = first_eligible_day(hired, employer.waiting_days, employer.first_effective)
        # Before September 2026 the application had no marital status. Afterwards new hires fill it in.
        family = people.family(person, today)
        marital = self._marital_status(person, family) if today >= MARITAL_STATUS_ADDED else None
        row = store.insert(
            "employee", id=rng.uuid(), user_id=user["id"], employer_id=employer.id,
            sub_entity_id=rng.pick(employer.sub_entities) if employer.sub_entities else None,
            sub_entity_2_id=rng.pick(employer.sub_entities_2) if employer.sub_entities_2 else None,
            first_name=person.first_name, last_name=person.last_name, date_of_birth=str(born),
            id_from_employer=f"{len(self.by_employer.get(employer.id, ())) + 1001}", gender=person.gender, address=home.address,
            mailing_address=home.address if rng.chance(0.88) else f"PO Box {rng.integer(10, 9999)}, {place.city}, {place.state} {place.zip_code}",
            custom_class_category=label,
            is_address_manually_verified=rng.chance(0.08), **home.fields, email=user["email"],
            personal_email=people.email(person.first_name, person.last_name, "mail.example") if rng.chance(0.7) else None,
            phone=user["phone_number"], **{"class": self.employers.class_name(employer, wage_type, employment_type, label, home.fields)},
            salary=salary, hire_date=str(hired), eligible_from=str(eligible), eligible_until=None, ssn=person.ssn, wage_type=wage_type,
            employment_type=employment_type, is_pregnant=False, is_smoker=person.is_smoker, citizenship_status=person.citizenship,
            marital_status=marital,
        )  # fmt: skip
        worker = Worker(row, user, person, employer, home, family,
                        rng.pick(("LOW", "MEDIUM", "HIGH"), (0.36, 0.44, 0.20)), hired)  # fmt: skip
        for member in worker.family:
            self._add_dependent(worker, member)
        self._log_change(worker)
        self.all.append(worker)
        self.by_employer.setdefault(employer.id, []).append(worker)
        self._plan_life(worker)
        if hired >= employer.first_effective - timedelta(days=60) and hired >= date(2025, 10, 1):
            store.schedule(
                rng.office_time(today + timedelta(days=rng.integer(1, 4))),
                self.enrollments.start_for_new_hire,
                worker,
            )
        return worker

    def _first_day(self, employer: Employer, born: date, wished: date) -> date:
        """Nobody started before turning 18 or before the company did. Who would have, started on any day since.

        Almost everybody starts on a working day. Shops and hospitals are open on Saturdays as well.
        """
        earliest = max(employer.founded, date.fromordinal(born.toordinal() + 18 * 366))
        if wished < earliest:
            wished = self.rng.day_between(earliest, self.store.today - timedelta(days=30))
        return wished if self.rng.chance(0.07) else working_day(wished)

    def _salary(
        self, employer: Employer, person: Person, wage_type: str, employment_type: str, state: str
    ) -> float:
        experience = np.clip((age_on(person.born, self.store.today) - 22) / 25, 0, 1)
        typical = (
            employer.industry.salary * (0.77 + 0.38 * experience) * (1.18 if wage_type == "SALARY" else 0.90)
        )
        pay = typical * float(np.exp(self.rng.np.normal(0, 0.24)))
        if employment_type == "PART_TIME":
            pay *= self.rng.uniform(*PART_TIME_SHARE)
        least = lowest_pay(state, employment_type, self.store.today.year)
        # Few are paid the minimum to the cent, so spread the lowest ones a little.
        return float(round(max(pay, least * self.rng.uniform(1.0, 1.12)) / 100) * 100)

    def _legal(self, salary: float, state: str, employment_type: str) -> float:
        """In whole hundreds, and never below the minimum wage of the state and the year."""
        return float(
            max(round(salary / 100) * 100, lowest_pay(state, employment_type, self.store.today.year))
        )

    @staticmethod
    def _marital_status(person: Person, family: list[Person]) -> str:
        roles = {m.role for m in family}
        return (
            "MARRIED"
            if "SPOUSE" in roles
            else "IN_DOMESTIC_PARTNERSHIP"
            if "DOMESTIC_PARTNER" in roles
            else "SINGLE"
        )

    def _add_dependent(self, worker: Worker, member: Person) -> None:
        if member.role == "CHILD":
            self._plan_26th_birthday(worker, member)
        partner = member.role != "CHILD"
        away = member.role == "CHILD" and age_on(member.born, self.store.today) >= 19 and self.rng.chance(0.3)
        home = (
            self.people.home(self.people.place_near(worker.home.place, 1.0), self.store.now)
            if away
            else worker.home
        )
        member.row = self.store.insert(
            "dependent", id=self.rng.uuid(), employee_id=worker.id, employer_id=worker.employer.id,
            first_name=member.first_name, last_name=member.last_name, gender=member.gender, date_of_birth=str(member.born),
            is_pregnant=False, is_smoker=member.is_smoker, is_disabled=member.is_disabled, ssn=member.ssn,
            citizenship_status=member.citizenship, residential_address=home.address, **home.fields,
            type="SPOUSE_OR_DOMESTIC_PARTNER" if partner else "CHILD_OR_OTHER_DEPENDENT", sub_type=member.role,
        )  # fmt: skip

    def _plan_26th_birthday(self, worker: Worker, child: Person) -> None:
        """Early in the month in which a child turns 26, the application takes it off the plan from the next month on."""
        month = date(child.born.year + 26, child.born.month, 1)
        if self.store.today < month <= self.settings.end_date:
            day = month + timedelta(days=self.rng.integer(1, 10))
            self.store.schedule(self.rng.office_time(day), self.enrollments.child_turns_26, worker, child)

    # ------------------------------------------------------------------ large employers, the only ones that can be fined
    def count_hours(self) -> None:
        """On the first of every month. The average over the year decides, in December, who is large in the next one."""
        today = self.store.today
        for employer in self.employers.all:
            if self.by_employer.get(employer.id):
                employer.hours.append(self._hours(employer))
        if today.month == 12:
            self.store.schedule(self.rng.office_time(today + timedelta(days=1)), self._look_back_on_the_year)
        self.store.schedule(self.store.midnight(first_of_next_month(today)), self.count_hours)

    def _hours(self, employer: Employer) -> int:
        """Of everybody who works there today, for a whole year, the way the law counts them."""
        return sum(
            FULL_TIME_BY_LAW if w.row["employment_type"] == "FULL_TIME" else HOURS_A_YEAR["PART_TIME"]
            for w in self.by_employer[employer.id]
            if w.left is None or w.left >= self.store.today
        )

    def _look_back_on_the_year(self) -> None:
        for employer in self.employers.all:
            if employer.hours:
                self._decide_who_is_large(employer, employer.hours)
                employer.hours = []

    def _decide_who_is_large(self, employer: Employer, hours: list[int]) -> None:
        average = sum(hours) / len(hours)
        self.store.update(
            "employer", employer.row, is_applicable_large_employer=average >= 50 * FULL_TIME_BY_LAW
        )

    # ------------------------------------------------------------------ what will happen to this person
    def _plan_life(self, worker: Worker) -> None:
        rng, store, today = self.rng, self.store, self.store.today
        last = self.settings.end_date
        years = max(0.0, (last - today).days / 365)
        if worker.employer.is_demo:
            return

        def sometime(rate: float, action: Any, office: bool = True) -> None:
            if rng.chance(1 - float(np.exp(-rate * years))):
                day = rng.day_between(today + timedelta(days=10), last)
                store.schedule(
                    rng.office_time(day) if office else self._own_time(worker, day), action, worker
                )

        sometime(
            worker.employer.industry.turnover * (1.5 if (today - worker.hired).days < 365 else 0.8),
            self._leave,
        )
        sometime(0.095, self._move, office=False)
        sometime(0.045, self._promote)
        sometime(0.012 if worker.row["employment_type"] == "FULL_TIME" else 0.06, self._change_hours)
        sometime(0.045, self._change_contact, office=False)
        sometime(0.025, self._leave_of_absence)
        age = age_on(worker.person.born, today)
        single = not any(m.role != "CHILD" for m in worker.family)
        if single and 22 <= age <= 55:
            sometime(0.045, self._marry)
        if 22 <= age <= 43:
            self._plan_child(worker)
        if not single:
            sometime(0.012, self._divorce)
        review = date(2026, worker.employer.review_month, rng.pick((1, 15)))
        if review > today + timedelta(days=90) and rng.chance(0.78):
            store.schedule(rng.office_time(review), self._raise_pay, worker)

    def _plan_child(self, worker: Worker) -> None:
        """A birth, and often the news of it months before. Births after the last day count too: some are on their way."""
        rng, store, today = self.rng, self.store, self.store.today
        last = self.settings.end_date + timedelta(days=200)
        if not rng.chance(1 - float(np.exp(-0.05 * (last - today).days / 365))):
            return
        birth = rng.day_between(today + timedelta(days=10), last)
        news = max(birth - timedelta(days=rng.integer(100, 215)), today + timedelta(days=rng.integer(1, 5)))
        if rng.chance(0.85) and news < birth:
            store.schedule(rng.office_time(news), self._expect_child, worker)
        told = self._own_time(worker, birth + timedelta(days=rng.integer(4, 21)))
        store.schedule(told, self._have_child, worker)

    def _own_time(self, worker: Worker, day: date) -> datetime:
        return self.rng.personal_time(self.rng.own_day(day), worker.row["state"])

    def _is_employed(self, worker: Worker) -> bool:
        return worker.left is None

    # ------------------------------------------------------------------ events
    def _update(self, worker: Worker, **values: Any) -> None:
        before = tuple(worker.row[c] for c in LOGGED)
        self.store.update("employee", worker.row, **values)
        if tuple(worker.row[c] for c in LOGGED) != before:
            self._log_change(worker)

    def _log_change(self, worker: Worker) -> None:
        """The application's own record of what changed. We compare our history with it."""
        self.store.insert(
            "employee_change_log", id=self.rng.uuid(), employee_id=worker.id, employer_id=worker.employer.id,
            residential_address=worker.row["address"], **{c: worker.row[c] for c in LOGGED}, event_timestamp=self.store.now,
        )  # fmt: skip

    def _raise_pay(self, worker: Worker) -> None:
        if self._is_employed(worker):
            factor = 1 + max(0.005, float(self.rng.np.normal(0.034, 0.012)))
            row = worker.row
            self._update(
                worker, salary=self._legal(row["salary"] * factor, row["state"], row["employment_type"])
            )

    def new_minimum_wage(self) -> None:
        """On 1 January the minimum wage goes up in some states. Whoever earns less gets a raise that day."""
        today = self.store.today
        for worker in self.all:
            row = worker.row
            least = lowest_pay(row["state"], row["employment_type"], today.year)
            # Somebody who has given notice still works, and is still paid, until the last day.
            if (worker.left is None or worker.left >= today) and row["salary"] < least:
                self._update(worker, salary=float(least))

    def _move(self, worker: Worker) -> None:
        if not self._is_employed(worker):
            return
        rng, old = self.rng, worker.home.place
        far = rng.chance(0.12)
        place = (
            self.people.place_in(rng.pick(self.settings.states)) if far else self.people.place_near(old, 0.5)
        )
        worker.home = home = self.people.home(place, self.store.now)
        group = self.employers.class_name(
            worker.employer,
            worker.row["wage_type"],
            worker.row["employment_type"],
            worker.row["custom_class_category"],
            home.fields,
        )
        salary = self._legal(worker.row["salary"], place.state, worker.row["employment_type"])
        self._update(worker, address=home.address, mailing_address=home.address, **home.fields, salary=salary,
                     **{"class": group})  # fmt: skip
        for member in worker.family:
            if member.role != "CHILD" or age_on(member.born, self.store.today) < 19:
                self.store.update("dependent", member.row, residential_address=home.address, **home.fields)
        if place.rating_area != old.rating_area:
            self.enrollments.life_event(worker, "RELOCATION")

    def _promote(self, worker: Worker) -> None:
        """A better job in the same company. For many who are paid by the hour that means a salary, and full-time work."""
        row, factor = worker.row, self.rng.uniform(*PROMOTION)
        wage_type, hours, label = row["wage_type"], row["employment_type"], row["custom_class_category"]
        if wage_type == "HOURLY" and self.rng.chance(0.45):
            if hours == "PART_TIME":
                factor /= self.rng.uniform(*PART_TIME_SHARE)
            wage_type, hours = "SALARY", "FULL_TIME"
            label = self.employers.label(worker.employer, wage_type)
        elif label == "Office" and self.rng.chance(0.6):
            label = "Management"
        self._new_job(worker, wage_type, hours, label, factor)

    def _change_hours(self, worker: Worker) -> None:
        row, share = worker.row, self.rng.uniform(*PART_TIME_SHARE)
        less = row["employment_type"] == "FULL_TIME"
        hours, factor = "PART_TIME" if less else "FULL_TIME", share if less else 1 / share
        self._new_job(worker, row["wage_type"], hours, row["custom_class_category"], factor)

    def _new_job(self, worker: Worker, wage_type: str, hours: str, label: str | None, factor: float) -> None:
        if not self._is_employed(worker):
            return
        row, old = worker.row, worker.row["class"]
        group = self.employers.class_name(worker.employer, wage_type, hours, label, row)
        self._update(worker, wage_type=wage_type, employment_type=hours, custom_class_category=label,
                     salary=self._legal(row["salary"] * factor, row["state"], hours), **{"class": group})  # fmt: skip
        if group != old:
            self.enrollments.class_changed(worker)

    def _change_contact(self, worker: Worker) -> None:
        if self._is_employed(worker):
            phone = self.people.phone(worker.row["state"])
            self.store.update("employee", worker.row, phone=phone)
            self.store.update("user", worker.user, phone_number=phone)

    def _leave_of_absence(self, worker: Worker) -> None:
        if self._is_employed(worker):
            start = self.store.today + timedelta(days=self.rng.integer(3, 25))
            self.store.insert(
                "leave_of_absence", id=self.rng.uuid(), start_date=str(start),
                end_date=str(start + timedelta(weeks=self.rng.integer(3, 14))), payment_by=self.rng.pick(("EMPLOYEE", "EMPLOYER")),
                employee_id=worker.id, employer_id=worker.employer.id,
            )  # fmt: skip

    def _leave(self, worker: Worker) -> None:
        if not self._is_employed(worker):
            return
        rng, store, today = self.rng, self.store, self.store.today
        last_day = today + timedelta(days=rng.integer(-3, 14))
        if not rng.chance(0.07):
            last_day = working_day(last_day, -1)
        worker.left = last_day
        # For somebody who leaves before the first eligible day this is before it as well: never eligible.
        until = end_of_month(last_day)
        self._update(
            worker,
            termination_date=str(last_day),
            termination_report_date=str(today),
            eligible_until=str(until),
        )
        self.enrollments.stop(worker, until)
        if rng.chance(0.07):
            day = last_day + timedelta(days=rng.integer(35, 150))
            store.schedule(rng.office_time(day), self._return, worker)

    def _return(self, worker: Worker) -> None:
        """Rehired. The old eligibility goes to its own table, because the employee row only holds the current one."""
        today, row = self.store.today, worker.row
        if row["eligible_until"] >= row["eligible_from"]:
            self.store.insert(
                "eligibility_history", id=self.rng.uuid(), employee_id=worker.id, employer_id=worker.employer.id,
                eligible_from=row["eligible_from"], eligible_until=row["eligible_until"],
            )  # fmt: skip
        worker.left, worker.hired = None, today
        eligible = first_eligible_day(today, worker.employer.waiting_days, worker.employer.first_effective)
        salary = self._legal(row["salary"], row["state"], row["employment_type"])
        self._update(worker, termination_date=None, termination_report_date=None, hire_date=str(today),
                     salary=salary, eligible_from=str(eligible), eligible_until=None)  # fmt: skip
        self.store.schedule(
            self.rng.office_time(today + timedelta(days=2)), self.enrollments.start_for_new_hire, worker
        )

    # ------------------------------------------------------------------ families change
    def _family_changed(self, worker: Worker) -> None:
        if self.store.today >= MARITAL_STATUS_ADDED:
            self.store.update(
                "employee", worker.row, marital_status=self._marital_status(worker.person, worker.family)
            )

    def _marry(self, worker: Worker) -> None:
        if (
            not self._is_employed(worker)
            or any(m.role != "CHILD" for m in worker.family)
            or len(worker.family) >= 5
        ):
            return
        spouse = self.people.partner(worker.person, self.store.today, "SPOUSE")
        worker.family.insert(0, spouse)
        if self.rng.chance(0.3) and worker.person.gender == "FEMALE":
            worker.person.last_name = spouse.last_name
            self.store.update("employee", worker.row, last_name=spouse.last_name)
            self.store.update("user", worker.user, last_name=spouse.last_name)
        self._add_dependent(worker, spouse)
        self._family_changed(worker)
        self.enrollments.life_event(worker, "MARRIED")

    def _mother(self, worker: Worker) -> tuple[str, Row] | None:
        """The employee or the partner, as far as the application knows."""
        partners = [("dependent", m, m.row) for m in worker.family if m.role != "CHILD"]
        for table, person, row in [("employee", worker.person, worker.row), *partners]:
            if person.gender == "FEMALE" and 18 <= age_on(person.born, self.store.today) <= 45:
                return table, row
        return None

    def _expect_child(self, worker: Worker) -> None:
        mother = self._mother(worker)
        if mother and self._is_employed(worker):
            self.store.update(*mother, is_pregnant=True)

    def _have_child(self, worker: Worker) -> None:
        if not self._is_employed(worker):
            return
        if mother := self._mother(worker):
            self.store.update(*mother, is_pregnant=False)
        if len(worker.family) < 5:
            born = self.store.today - timedelta(days=self.rng.integer(4, 21))
            child = self.people.person(born, self.store.today, worker.person.last_name, role="CHILD")
            child.care = "ABOVE_AVERAGE" if self.rng.chance(0.5) else "MODERATE"
            worker.family.append(child)
            self._add_dependent(worker, child)
            self.enrollments.life_event(worker, "NEW_DEPENDENT")

    def _divorce(self, worker: Worker) -> None:
        partner = next((m for m in worker.family if m.role != "CHILD"), None)
        if self._is_employed(worker) and partner:
            worker.family.remove(partner)
            self._family_changed(worker)
            self.enrollments.life_event(worker, "DIVORCED")

    # ------------------------------------------------------------------ mistakes people make
    def add_duplicates(self, count: int) -> None:
        """Someone enters an employee twice and deletes the extra record a day later."""
        for _ in range(count):
            day = self.rng.day_between(date(2025, 11, 1), self.settings.end_date - timedelta(days=4))
            self.store.schedule(self.rng.office_time(day), self._duplicate)

    def _duplicate(self) -> None:
        rng, store = self.rng, self.store
        working = [w for w in self.all if self._is_employed(w)]
        if not working:
            return
        original = rng.pick(working)
        user = self.employers.user(original.employer.id, original.employer.domain, original.person.first_name, original.person.last_name,
                                   status="PENDING_INVITATION")  # fmt: skip
        copy = {k: v for k, v in original.row.items() if k not in ("created_at", "updated_at")}
        row = store.insert(
            "employee",
            **{
                **copy,
                "id": rng.uuid(),
                "user_id": user["id"],
                "email": user["email"],
                "termination_date": None,
            },
        )

        def remove() -> None:
            store.delete("employee", row)
            store.delete("user", user)

        store.schedule(rng.office_time(store.today + timedelta(days=1)), remove)
