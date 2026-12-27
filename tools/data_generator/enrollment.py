"""Enrollment: who is invited, what they answer, which plan they pick, and what the carrier does with it.

The way people pick a plan here is deliberately simpler than, and separate from, the recommendation in the
pipeline. Otherwise report 1 would only measure whether the generator agrees with itself.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import numpy as np

from tools.data_generator.employees import Employees, Worker
from tools.data_generator.employers import Employer, Employers, metadata
from tools.data_generator.people import Person, age_on, end_of_month, first_of_next_month
from tools.data_generator.plans import Plan, PlanFeed, tobacco_prices
from tools.data_generator.reference_lists import CLINICS, COMPANY_WORDS, DRUGS, SPECIALTIES, WAIVE_REASONS
from tools.data_generator.settings import (
    CORRECTION_DATE,
    MARITAL_STATUS_ADDED,
    PLAN_YEARS,
    Random,
    Settings,
    at,
)
from tools.data_generator.store import Row, Store

USUAL_COST = {"ESSENTIAL": 500, "MODERATE": 2_400, "ABOVE_AVERAGE": 9_000, "EXTENSIVE": 32_000}
# Dollars a year by which people favour a metal level beyond the numbers: many go for "the one in the middle".
APPEAL = {"silver": 1_700, "gold": 500, "expanded_bronze": -100, "bronze": -300}
WORRY = {"LOW": 1.30, "MEDIUM": 0.95, "HIGH": 0.55}
DENTAL = (("Brightsmile Dental", 24, 1500), ("Clearview Dental Plan", 33, 2000))
VISION = (("Clearview Vision", 8, 150), ("Horizon Eye Care", 12, 200))
MEDICARE_AGE = 65
Covered = list[tuple[Person, Row]]  # people with their row in `insured`


@dataclass
class Enrollment:
    row: Row
    worker: Worker
    year: int
    effective: date
    closes: date
    insured: Covered
    allowance: int
    plan: Plan | None = None
    covered: Covered = field(default_factory=list)
    benefits: list[Row] = field(default_factory=list)
    applications: list[Row] = field(default_factory=list)
    is_over: bool = False

    @property
    def until(self) -> date:
        return date.fromisoformat(self.row["effective_until"])

    @property
    def is_submitted(self) -> bool:
        return any(b["status"] != "IN_CART" for b in self.benefits)

    @property
    def is_confirmed(self) -> bool:
        return any(b["status"] in ("ENROLLMENT_CONFIRMED", "ACTIVE") for b in self.benefits)


class PlanShelf:
    """The plans of one state and year as arrays, so that a whole household can be priced at once."""

    def __init__(self, plans: list[Plan], areas: list[str]) -> None:
        self.plans = plans
        self.areas = {a: i for i, a in enumerate(areas)}
        self.index = {p.plan_id: i for i, p in enumerate(plans)}
        self.prices = np.full((len(plans), len(areas), 66), np.nan)
        self.tobacco = self.prices.copy()
        for i, plan in enumerate(plans):
            for area, prices in plan.prices.items():
                self.prices[i, self.areas[area]] = prices
                self.tobacco[i, self.areas[area]] = tobacco_prices(prices, plan.carrier)
        self.deductible = np.array([p.deductible for p in plans], float)
        self.limit = np.array([p.out_of_pocket_max for p in plans], float)
        self.share = np.array([p.coinsurance / 100 for p in plans])
        self.has_copays = np.array([p.style == "copay" for p in plans])
        self.withdrawn = np.array([p.withdrawn_on is not None for p in plans])
        self.is_catastrophic = np.array([p.metal == "catastrophic" for p in plans])
        self.appeal = np.array([APPEAL.get(p.metal, 0) for p in plans], float)


class Enrollments:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        feed: PlanFeed,
        employers: Employers,
        employees: Employees,
        rng: Random,
    ) -> None:
        self.settings = settings
        self.store = store
        self.feed = feed
        self.employers = employers
        self.employees = employees
        self.rng = rng
        self.count = 0
        self.shelves = {
            (state, year): PlanShelf(feed.plans[state, year], feed.geography.areas(state))
            for state in settings.states
            for year in PLAN_YEARS
        }

    # ------------------------------------------------------------------ invitations
    def create_preference_options(self) -> None:
        texts = {
            "v1": (
                ("LOW", "I want few surprises"),
                ("MEDIUM", "I can handle some risk"),
                ("HIGH", "I accept high bills for a low premium"),
            ),
            "v2": (
                ("LOW", "Protect me from big bills"),
                ("MEDIUM", "Balance price and protection"),
                ("HIGH", "Keep my monthly price low"),
            ),
        }
        for version, options in texts.items():
            for order, (value, label) in enumerate(options, 1):
                self.store.insert("shopping_preference_option", type="FINANCIAL_RISK_TOLERANCE", version=version, value=value,
                                  label=label, display_order=order)  # fmt: skip

    def watch(self, employer: Employer, year: int) -> None:
        """Put the opening day of a new enrollment window on the calendar."""
        opens = at(date.fromisoformat(employer.periods[year]["onboarding_from"]), 14)
        self.store.schedule(max(opens, self.store.now), self._open, employer, year)

    def _open(self, employer: Employer, year: int) -> None:
        period = employer.periods[year]
        for worker in list(self.employees.by_employer.get(employer.id, ())):
            eligible = date.fromisoformat(worker.row["eligible_from"])
            if self._may_choose(worker) and eligible <= date(year, 12, 31):
                effective = max(date.fromisoformat(period["effective_from"]), eligible)
                self._invite(worker, year, effective, date.fromisoformat(period["onboarding_until"]))

    def _may_choose(self, worker: Worker) -> bool:
        return worker.left is None and self.employers.has_allowance(worker.employer, worker.row["class"])

    def start_for_new_hire(self, worker: Worker, occurred: date | None = None) -> None:
        """People hired outside the yearly window get a window of their own. `occurred`: the day that made them eligible."""
        if not self._may_choose(worker):
            return
        today = self.store.today
        eligible = date.fromisoformat(worker.row["eligible_from"])
        for year, period in worker.employer.periods.items():
            effective = max(eligible, date.fromisoformat(period["effective_from"]))
            if effective <= today:
                effective = first_of_next_month(today)
            is_open = date.fromisoformat(period["onboarding_from"]) <= today
            already = any(e.year == year and not e.is_over for e in worker.enrollments)
            if is_open and not already and effective.year == year:
                days = min(max(12, (effective - today).days - 3), 45)
                enrollment = self._invite_specially(worker, effective, days)
                if enrollment:
                    self._life_event_row(enrollment, "ELIGIBILITY", occurred or worker.hired)

    def class_changed(self, worker: Worker) -> None:
        """Some classes have no allowance. Who moves into one loses the coverage, who moves out of one can choose."""
        today = self.store.today
        if self._may_choose(worker):
            self.start_for_new_hire(worker, today)
        else:
            self.stop(worker, end_of_month(today))

    def life_event(self, worker: Worker, kind: str) -> None:
        """Marriage, a new child, a divorce or a move opens a new window before the year is over."""
        today = self.store.today
        effective = first_of_next_month(today)
        if effective.year != today.year or not self._may_choose(worker) or not self._running(worker):
            return
        enrollment = self._invite_specially(worker, effective, self.rng.integer(30, 45))
        if enrollment:
            occurred = today - timedelta(days=self.rng.integer(0, 10))
            self._life_event_row(enrollment, kind if self.rng.chance(0.97) else "OTHER", occurred)

    def _running(self, worker: Worker) -> list[Enrollment]:
        """The enrollments of today, whatever the answer was."""
        today = self.store.today
        return [e for e in worker.enrollments if e.effective <= today <= e.until and not e.is_over]

    def _life_event_row(
        self, enrollment: Enrollment, kind: str, occurred: date, reason: str | None = None
    ) -> None:
        self.store.insert(
            "qualifying_life_event", id=self.rng.uuid(), type=kind, onboarding_period_id=enrollment.row["id"],
            employee_id=enrollment.worker.id, employer_id=enrollment.worker.employer.id,
            other_reason=reason or ("Lost other coverage" if kind == "OTHER" else None), occurred_on=str(occurred),
        )  # fmt: skip

    def _invite_specially(self, worker: Worker, effective: date, days: int) -> Enrollment | None:
        """A window outside the yearly one. It closes in time for a start in the same year, or doesn't open at all."""
        today = self.store.today
        closes = min(today + timedelta(days=days), date(effective.year, 11, 29))
        return (
            self._invite(worker, effective.year, effective, closes, special=True) if closes > today else None
        )

    def _invite(
        self, worker: Worker, year: int, effective: date, closes: date, special: bool = False
    ) -> Enrollment:
        rng, store = self.rng, self.store
        # Some have a plan of their own and only report it. From 65 on that is often Medicare.
        has_medicare = any(age_on(m.born, effective) >= MEDICARE_AGE for m in (worker.person, *worker.family))
        kind = "REPORTING" if not special and rng.chance(0.08 if has_medicare else 0.03) else "SHOPPING"
        enrollment = self._new_period(worker, effective, closes, kind, special)
        if rng.chance(0.3):
            self._log(
                enrollment, "ENROLLMENT_TEAM_ASSIGNED", system=True, team=worker.employer.enrollment_team
            )
        if not rng.chance(0.06):  # some never open the invitation
            store.schedule(self._visit(enrollment, store.today, late=False), self._log_in, enrollment)
        return enrollment

    def _visit(self, enrollment: Enrollment, first: date, late: bool) -> datetime:
        """When somebody next opens the application, in the hours in which people do such things."""
        rng, state = self.rng, enrollment.worker.row["state"]
        moment = rng.personal_time(rng.day_in_window(first, enrollment.closes, late), state)
        if moment < self.store.now + timedelta(hours=1):
            moment = rng.personal_time(self.store.today + timedelta(days=1), state)
        return self._in_time(enrollment, moment)

    def _in_time(self, enrollment: Enrollment, moment: datetime) -> datetime:
        """People know the deadline: they come in the last evening, not after it. Who is too late anyway stays late."""
        deadline = self.store.midnight(enrollment.closes + timedelta(days=1))
        latest = deadline - timedelta(minutes=self.rng.integer(60, 420))
        return max(min(moment, latest), self.store.now + timedelta(minutes=5))

    def _new_period(
        self, worker: Worker, effective: date, closes: date, kind: str, special: bool
    ) -> Enrollment:
        store, employer, row, year = self.store, worker.employer, worker.row, effective.year
        self.count += 1
        # Nobody can put a child of 26 on the plan.
        household = [
            m for m in (worker.person, *worker.family) if m.role != "CHILD" or age_on(m.born, effective) < 26
        ]
        allowance = self.employers.allowance(
            employer, year, row["class"], age_on(worker.person.born, effective), family_unit(household)
        )
        for old in worker.enrollments:
            if old.row["is_active"] and old.year == year:
                store.update("onboarding_period", old.row, is_active=False)
        period = store.insert(
            "onboarding_period", id=self.rng.uuid(), type=kind, employee_id=worker.id, employer_id=employer.id,
            enrollment_period_id=employer.periods[year]["id"], is_active=True, onboarding_from=str(store.today),
            onboarding_until=str(closes), effective_from=str(effective), effective_until=f"{year}-12-31", allowance=allowance,
            is_special_enrollment=special, is_waived=False, **{"class": row["class"]}, enrollment_team_id=employer.enrollment_team,
            enrollment_tags=[],
        )  # fmt: skip
        insured = [(member, self._insured_row(worker, member, period)) for member in household]
        enrollment = Enrollment(period, worker, year, effective, closes, insured, allowance)
        worker.enrollments.append(enrollment)
        store.schedule(store.midnight(closes + timedelta(days=1)), self._close_window, enrollment)
        return enrollment

    def _insured_row(self, worker: Worker, member: Person, period: Row) -> Row:
        """The household is frozen as it is at this moment: later moves don't change it."""
        row = worker.row
        source = row if member is worker.person else member.row
        is_employee = member is worker.person
        address = {c: source[c] for c in ("fips_code", "rating_area", "state", "zip_code", "locality", "street_name", "street_number",
                                          "subpremise", "latitude", "longitude", "county_resolution_source", "geocoded_fips_code",
                                          "address_resolved_at")}  # fmt: skip
        return self.store.insert(
            "insured", id=self.rng.uuid(), type="EMPLOYEE" if is_employee else source["type"], first_name=source["first_name"],
            last_name=source["last_name"], date_of_birth=str(member.born), gender=member.gender,
            residential_address=source["address"] if is_employee else source["residential_address"], is_smoker=member.is_smoker,
            is_pregnant=source["is_pregnant"], is_disabled=member.is_disabled, ssn=member.ssn, period_id=period["id"], anticipated_care_level=None,
            citizenship_status=member.citizenship, employment_type=row["employment_type"] if is_employee else None,
            mailing_address=row["mailing_address"] if is_employee else None, wage_type=row["wage_type"] if is_employee else None,
            subtype=None if is_employee else source["sub_type"], company_email=row["email"] if is_employee else None,
            personal_email=row["personal_email"] if is_employee else None, phone_number=row["phone"] if is_employee else None, **address,
            custom_class_category=row["custom_class_category"] if is_employee else None,
            marital_status=row["marital_status"] if is_employee else None, employer_id=worker.employer.id, employee_id=worker.id,
            dependent_id=None if is_employee else source["id"],
        )  # fmt: skip

    def _close_window(self, enrollment: Enrollment) -> None:
        """`is_active` means that somebody can still choose. It ends with a decision or with the deadline."""
        if enrollment.row["is_active"]:
            self.store.update("onboarding_period", enrollment.row, is_active=False)

    def _is_open(self, enrollment: Enrollment) -> bool:
        return bool(enrollment.row["is_active"]) and enrollment.worker.left is None

    def _start_after_the_choice(self, enrollment: Enrollment) -> bool:
        """Coverage starts on the first of a month after the choice. False: that is too late for this year."""
        earliest = first_of_next_month(
            self.store.day_of(self.store.now + timedelta(hours=3))
        )  # choosing takes a while
        if enrollment.effective >= earliest:
            return True
        if earliest.year != enrollment.year:
            return False
        enrollment.effective = earliest
        self.store.update("onboarding_period", enrollment.row, effective_from=str(earliest))
        self._log(enrollment, "EFFECTIVE_FROM_UPDATE", system=True, effective_from=str(earliest))
        return True

    # ------------------------------------------------------------------ answers
    def _log_in(self, enrollment: Enrollment) -> None:
        """The first look: the questions are answered at once, the choice often waits for another day."""
        rng, store, worker = self.rng, self.store, enrollment.worker
        if not self._is_open(enrollment):
            return
        store.update("user", worker.user, status="ACTIVATED")
        store.update("onboarding_period", enrollment.row, last_user_login=store.now)
        if store.today >= MARITAL_STATUS_ADDED and worker.row["marital_status"] is None:
            status = Employees._marital_status(worker.person, worker.family)
            store.update("employee", worker.row, marital_status=status)
            store.update("insured", enrollment.insured[0][1], marital_status=status)
        if enrollment.row["type"] == "REPORTING":
            store.schedule(
                store.now + timedelta(minutes=rng.integer(6, 40)), self._report_own_plan, enrollment
            )
            return
        for member, row in enrollment.insured:
            if not rng.chance(0.07):  # some skip the question; the pipeline then assumes moderate care
                store.update("insured", row, anticipated_care_level=member.care)
        if not rng.chance(0.05):
            store.insert(
                "shopping_preference", onboarding_period_id=enrollment.row["id"], employee_id=worker.id, employer_id=worker.employer.id,
                type="FINANCIAL_RISK_TOLERANCE", version="v1" if enrollment.year == 2026 else "v2", value=worker.risk_tolerance,
            )  # fmt: skip
        if rng.chance(0.36):
            self._drugs(enrollment)
        if rng.chance(0.31):
            self._doctors(enrollment)
        answer = self._answer(enrollment)
        soon = store.now + timedelta(minutes=rng.integer(8, 55))
        if store.today >= enrollment.closes or rng.chance(0.42):
            if answer:
                store.schedule(soon, answer, enrollment)
            return
        # Some put a plan in the cart to think about. Not when waiting can move the start, and with it the price.
        if answer != self._waive and enrollment.effective > enrollment.closes and rng.chance(0.4):
            store.schedule(soon, self._put_aside, enrollment)
        if answer:
            next_visit = self._visit(enrollment, store.today + timedelta(days=1), late=True)
            store.schedule(next_visit, self._come_back, enrollment, answer)

    def _put_aside(self, enrollment: Enrollment) -> None:
        if self._is_open(enrollment):
            covered = self._covered(enrollment)
            if choice := self._pick_plan(enrollment, covered):
                enrollment.plan, enrollment.covered = choice[0], covered
                self._add_benefit(enrollment, *choice, covered)

    def _come_back(self, enrollment: Enrollment, answer: Callable[[Enrollment], None]) -> None:
        if self._is_open(enrollment):
            self.store.update("onboarding_period", enrollment.row, last_user_login=self.store.now)
            soon = self.store.now + timedelta(minutes=self.rng.integer(4, 35))
            self.store.schedule(soon, answer, enrollment)

    def _answer(self, enrollment: Enrollment) -> Callable[[Enrollment], None] | None:
        """Choose, say no, or never decide. People who can be insured elsewhere say no more often."""
        worker, age = enrollment.worker, age_on(enrollment.worker.person.born, enrollment.effective)
        if age >= MEDICARE_AGE:
            weights = (0.10, 0.86, 0.04)
        elif self._older(enrollment):  # has an answer for this year already
            weights = (0.78, 0.06, 0.16)
        elif age < 26 or any(m.role == "SPOUSE" for m in worker.family):
            weights = (0.70, 0.25, 0.05)
        else:
            weights = (0.86, 0.09, 0.05)
        return self.rng.pick((self._choose, self._waive, None), weights)

    def _drugs(self, enrollment: Enrollment) -> None:
        for name, code in self.rng.sample(DRUGS, self.rng.integer(1, 3)):
            strength = self.rng.pick((5, 10, 20, 40, 50, 100))
            self.store.insert(
                "drug_preference", external_id=f"RX-{code}-{strength}", med_id=int(code) % 100_000 + strength, rx_cui_id=code,
                name=f"{name} {strength} mg", onboarding_period_id=enrollment.row["id"], employee_id=enrollment.worker.id,
                employer_id=enrollment.worker.employer.id,
            )  # fmt: skip

    def _doctors(self, enrollment: Enrollment) -> None:
        fake, seen, rng = self.employers.people.fake, set(), self.rng
        for _ in range(rng.integer(1, 2)):
            npi = invalid_npi(rng.integer(100_000_000, 199_999_999))
            if npi in seen:
                continue
            seen.add(npi)
            kind, specialty = "individual", rng.pick(SPECIALTIES)
            name = f"{fake.first_name()} {fake.last_name()}, MD"
            if rng.chance(0.12):  # some name the place they go to instead of a doctor
                kind, specialty = "organization", rng.pick(CLINICS)
                name = f"{rng.pick(COMPANY_WORDS)} {specialty}"
            self.store.insert(
                "provider_preference", npi=npi, name=name, specialty=specialty,
                phone=self.employers.people.phone(enrollment.worker.row["state"]), provider_type=kind,
                onboarding_period_id=enrollment.row["id"], employee_id=enrollment.worker.id, employer_id=enrollment.worker.employer.id,
            )  # fmt: skip

    def _waive(self, enrollment: Enrollment) -> None:
        if not self._is_open(enrollment):
            return
        if self._older(enrollment) and not self._start_after_the_choice(enrollment):
            return
        reason = self._why_not(enrollment)
        self.store.update(
            "onboarding_period",
            enrollment.row,
            is_active=False,
            is_waived=True,
            waived_at=self.store.now,
            waived_reason=reason,
        )
        self._log(enrollment, "WAIVED", reason=reason)
        self._replace_older(enrollment)

    def _why_not(self, enrollment: Enrollment) -> str:
        """A reason that can be true: nobody is on a spouse's plan without a spouse."""
        worker, age = enrollment.worker, age_on(enrollment.worker.person.born, enrollment.effective)
        if age >= MEDICARE_AGE:
            return "Has Medicare"
        can_be_true = {
            "Covered by a spouse's plan": any(m.role == "SPOUSE" for m, _ in enrollment.insured),
            "Covered by a parent's plan": age < 26,
            "Has Medicaid": worker.row["salary"] < 40_000,
        }
        reasons = [(reason, weight) for reason, weight in WAIVE_REASONS if can_be_true.get(reason, True)]
        return self.rng.pick([r for r, _ in reasons], [w for _, w in reasons])

    def _older(self, enrollment: Enrollment) -> list[Enrollment]:
        """Earlier enrollments for the same year that still count."""
        return [
            e
            for e in enrollment.worker.enrollments
            if e is not enrollment and e.year == enrollment.year and not e.is_over
        ]

    def _covered(self, enrollment: Enrollment) -> Covered:
        """Most cover everyone. Some only themselves, because the family has other insurance. Who is 65 has Medicare."""
        me, *family = enrollment.insured
        if family and self.rng.chance(0.14):
            return [me]
        ages = [age_on(member.born, enrollment.effective) for member, _ in family]
        return [me] + [
            m
            for m, age in zip(family, ages, strict=True)
            if (age < 26 or m[0].role != "CHILD") and (age < MEDICARE_AGE or self.rng.chance(0.08))
        ]

    # ------------------------------------------------------------------ choosing a plan
    def _premiums(self, enrollment: Enrollment, covered: Covered) -> tuple[PlanShelf, np.ndarray]:
        """Every plan of the state with its price for these people. NaN: not sold where they live."""
        me = enrollment.insured[0][1]
        shelf = self.shelves[me["state"], enrollment.year]
        area = shelf.areas[me["rating_area"]]
        people = [member for member, _ in covered]
        return shelf, household_premium(
            shelf.prices[:, area], shelf.tobacco[:, area], people, enrollment.effective
        )

    def _pick_plan(self, enrollment: Enrollment, covered: Covered) -> tuple[Plan, float] | None:
        """Price first, a rough idea of the bills second, and a fair amount of chance."""
        rng, worker = self.rng, enrollment.worker
        shelf, premium = self._premiums(enrollment, covered)
        usual = sum(USUAL_COST[member.care] for member, _ in covered)
        family = 1 if len(covered) == 1 else 2
        deductible = np.where(shelf.has_copays, shelf.deductible * 0.6, shelf.deductible) * family
        bills = np.minimum(
            shelf.limit * family,
            np.minimum(usual, deductible) + np.maximum(0, usual - deductible) * shelf.share,
        )
        score = (
            1.15 * np.maximum(0, premium - enrollment.allowance) * 12
            + WORRY[worker.risk_tolerance] * bills
            - shelf.appeal
        )
        score = score + rng.np.gumbel(0, 430 * family**0.5, len(score))
        if worker.last_plan in shelf.index and rng.chance(0.62):
            score[shelf.index[worker.last_plan]] -= 6_000  # staying is easier than comparing again
        too_old = any(age_on(member.born, enrollment.effective) >= 30 for member, _ in covered)
        blocked = np.isnan(premium) | (shelf.is_catastrophic & too_old)
        if enrollment.year == 2026 and self.store.today >= CORRECTION_DATE:
            blocked |= shelf.withdrawn
        if blocked.all():
            return None
        best = int(np.argmin(np.where(blocked, np.inf, score)))
        return shelf.plans[best], float(premium[best])

    def _shown_deductible(self, plan: Plan, year: int, family: bool) -> int:
        """What the website showed at that moment: from June 2026 the corrected number."""
        amount = plan.deductible
        if (
            year == 2026
            and self.store.today >= CORRECTION_DATE
            and any(c.plan_id == plan.plan_id and c.change == "CORRECTED" for c in self.feed.corrections)
        ):
            amount += 500
        return amount * (2 if family else 1)

    def _choose(self, enrollment: Enrollment) -> None:
        rng, store, planned = self.rng, self.store, enrollment.effective
        if not self._is_open(enrollment) or not self._start_after_the_choice(enrollment):
            return
        if enrollment.benefits:  # put aside at the first visit
            aside, covered = enrollment.benefits[0], enrollment.covered
            is_outdated = enrollment.effective != planned or self._is_corrected_since(aside["created_at"])
            if is_outdated or rng.chance(0.25):
                self._change_mind(enrollment, aside, covered)
            else:
                self._check_out(enrollment, aside, covered)
            return
        covered = self._covered(enrollment)
        choice = self._pick_plan(enrollment, covered)
        if choice is None:
            return
        if rng.chance(0.07):  # picked one, looked again, took another
            first = self._add_benefit(enrollment, choice[0], choice[1], covered)
            store.schedule(
                store.now + timedelta(minutes=rng.integer(3, 50)),
                self._change_mind,
                enrollment,
                first,
                covered,
            )
            return
        self._put_in_cart(enrollment, choice, covered)

    def _change_mind(self, enrollment: Enrollment, first: Row, covered: Covered) -> None:
        store = self.store
        if not self._is_open(enrollment):
            return
        for _, row in covered:
            store.delete("benefit_to_insured", store.current["benefit_to_insured"][first["id"], row["id"]])
        store.delete("benefit", first)
        enrollment.benefits.remove(first)
        self._log(enrollment, "BENEFIT_REMOVED", benefits=[first])
        choice = self._pick_plan(enrollment, covered)
        if choice:
            self._put_in_cart(enrollment, choice, covered)

    def _is_corrected_since(self, moment: datetime) -> bool:
        """The insurers corrected plans that day. Who looks again sees other numbers, or doesn't find the plan any more."""
        return self.store.day_of(moment) < CORRECTION_DATE <= self.store.today

    def _put_in_cart(self, enrollment: Enrollment, choice: tuple[Plan, float], covered: Covered) -> None:
        enrollment.plan, enrollment.covered = choice[0], covered
        self._check_out(enrollment, self._add_benefit(enrollment, *choice, covered), covered)

    def _check_out(self, enrollment: Enrollment, medical: Row, covered: Covered) -> None:
        """Dental and vision come on top. Then the employee submits, or somebody in an office does it for them."""
        rng, store = self.rng, self.store
        chosen = [medical]
        period = enrollment.worker.employer.periods[enrollment.year]
        for enabled, kind, options in (
            ("is_dental_enabled", "SUPPLEMENTAL_DENTAL", DENTAL),
            ("is_vision_enabled", "SUPPLEMENTAL_VISION", VISION),
        ):
            if period[enabled] and rng.chance(0.42):
                chosen.append(self._add_supplemental(enrollment, kind, rng.pick(options), covered))
        enrollment.worker.last_plan = medical["external_plan_id"]
        if rng.chance(0.025):  # some leave it in the cart forever
            return
        moment, how = store.now + timedelta(minutes=rng.integer(2, 25)), "BY_EMPLOYEE"
        if rng.chance(0.22):
            office = rng.office_time(store.today + timedelta(days=1))
            if self._can_wait_until(enrollment, store.day_of(office)):
                moment = office
                how = rng.pick(("BY_AGENT", "BY_OPERATOR", "BY_EMPLOYER_ADMIN"), (0.7, 0.2, 0.1))
        store.schedule(moment, self._submit, enrollment, chosen, how)

    def _can_wait_until(self, enrollment: Enrollment, day: date) -> bool:
        """The office is too late when the window has closed, the start has passed or the plan has been corrected by then."""
        is_in_time = day <= enrollment.closes and first_of_next_month(day) <= enrollment.effective
        return is_in_time and not self.store.today < CORRECTION_DATE <= day

    def _add_benefit(self, enrollment: Enrollment, plan: Plan, premium: float, covered: Covered) -> Row:
        premium = round(premium, 2)
        employer_pays = round(min(premium, enrollment.allowance), 2)
        market = {"on": "ON_EXCHANGE", "off": "OFF_EXCHANGE"}.get(plan.market) or self.rng.pick(
            ("ON_EXCHANGE", "OFF_EXCHANGE"), (0.3, 0.7)
        )
        family = len(covered) > 1
        return self._benefit(
            enrollment, covered, benefit_type="MAJOR_MEDICAL", external_plan_id=plan.plan_id, premium=premium,
            self_pay_amount=round(premium - employer_pays, 2), is_hsa_eligible=plan.is_hsa, plan_name=plan.name,
            carrier_name=plan.carrier.name, deductible=self._shown_deductible(plan, enrollment.year, family),
            max_out_of_pocket=plan.out_of_pocket_max * (2 if family else 1),
            plan_benefits_summary_url=f"https://www.{plan.carrier.domain}/sbc/{plan.year}/{plan.plan_id}.pdf",
            employee_monthly_contribution=round(premium - employer_pays, 2), employer_monthly_contribution=employer_pays,
            plan_market=market, plan_self_enroll_type=self.rng.pick(("SELF_ENROLL", "NOT_SELF_ENROLL"), (0.35, 0.65)),
            plan_policy_type="IFP", extended_plan_details=metadata(metal=plan.metal, network=plan.network_type),
        )  # fmt: skip

    def _add_medicare(
        self, enrollment: Enrollment, count: int, covered: Covered, other: tuple[Plan, float] | None
    ) -> Row:
        """Medicare as people report it. Next to a plan for the younger ones in the family it is a combined plan."""
        premium = round(sum(self.rng.uniform(190, 430) for _ in range(count)) + (other[1] if other else 0), 2)
        employer_pays = round(min(premium, enrollment.allowance), 2)
        names, carriers = ["Medicare with a supplement"], ["Medicare"]
        if other:
            names.insert(0, other[0].name)
            carriers.insert(0, other[0].carrier.name)
        return self._benefit(
            enrollment, covered, benefit_type="MAJOR_MEDICAL", premium=premium, self_pay_amount=round(premium - employer_pays, 2),
            is_hsa_eligible=False, plan_name=" + ".join(names), carrier_name=" + ".join(carriers), is_combined_plan=other is not None,
            employee_monthly_contribution=round(premium - employer_pays, 2), employer_monthly_contribution=employer_pays,
            plan_policy_type="MEDICARE_IFP" if other else "MEDICARE",
        )  # fmt: skip

    def _add_supplemental(
        self,
        enrollment: Enrollment,
        kind: str,
        option: tuple[str, int, int],
        covered: Covered,
    ) -> Row:
        carrier, price, limit = option
        premium = round(price * (1 + 0.8 * (len(covered) - 1)), 2)
        return self._benefit(
            enrollment, covered, benefit_type=kind, premium=premium, self_pay_amount=premium, plan_name=f"{carrier} Standard",
            carrier_name=carrier, deductible=50 if "DENTAL" in kind else 0, max_out_of_pocket=limit, employee_monthly_contribution=premium,
            employer_monthly_contribution=0.0, is_hsa_eligible=False, plan_market="OFF_EXCHANGE",
        )  # fmt: skip

    def _benefit(self, enrollment: Enrollment, covered: Covered, **values: object) -> Row:
        rng, worker = self.rng, enrollment.worker
        defaults = {
            "status": "IN_CART", "is_impersonated": False, "is_plan_manually_entered": False, "self_report_type": "NOT_APPLICABLE",
            "is_combined_plan": False, "plan_self_enroll_type": "UNKNOWN", "is_carrier_special_requests_confirmed": False,
            "is_state_exchange_special_requests_confirmed": False, "is_monthly_auto_pay_date_end_of_month": False,
        }  # fmt: skip
        row = self.store.insert(
            "benefit", id=rng.uuid(), period_id=enrollment.row["id"], employer_id=worker.employer.id, employee_id=worker.id,
            **{**defaults, **values},
        )  # fmt: skip
        for _, insured in covered:
            self.store.insert("benefit_to_insured", benefit_id=row["id"], insured_id=insured["id"])
        enrollment.benefits.append(row)
        return row

    def _report_own_plan(self, enrollment: Enrollment) -> None:
        """People who already have a plan of their own only report it."""
        if not self._is_open(enrollment):
            return
        soon = self.store.now + timedelta(minutes=5)
        ages = [age_on(member.born, enrollment.effective) for member, _ in enrollment.insured]
        if max(ages) >= MEDICARE_AGE:
            self.store.schedule(soon, self._report, enrollment, self._own_medicare(enrollment, ages), True)
            return
        covered = self._covered(enrollment)
        if choice := self._pick_plan(enrollment, covered):
            enrollment.plan, enrollment.covered = choice[0], covered
            benefit = self._add_benefit(enrollment, *choice, covered)
            self.store.schedule(soon, self._report, enrollment, benefit, self.rng.chance(0.4))

    def _own_medicare(self, enrollment: Enrollment, ages: list[int]) -> Row:
        """Who is 65 has Medicare, the others have a plan together. A child who turns 26 this year isn't on it."""
        older = [pair for pair, age in zip(enrollment.insured, ages, strict=True) if age >= MEDICARE_AGE]
        last_day = date(enrollment.year, 12, 31)
        younger = [pair for pair, age in zip(enrollment.insured, ages, strict=True)
                   if age < MEDICARE_AGE and (pair[0].role != "CHILD" or age_on(pair[0].born, last_day) < 26)]  # fmt: skip
        other = self._pick_plan(enrollment, younger) if younger else None
        enrollment.covered = older + younger if other else older
        return self._add_medicare(enrollment, len(older), enrollment.covered, other)

    def _same_plan(self, new: Enrollment, plan: Plan, covered: Covered) -> tuple[Plan, float] | None:
        """The plan somebody had, for its price today. None after a move to where it isn't sold."""
        shelf, premiums = self._premiums(new, covered)
        premium = float(premiums[shelf.index[plan.plan_id]]) if plan.plan_id in shelf.index else np.nan
        return None if np.isnan(premium) else (plan, premium)

    def _report(self, enrollment: Enrollment, benefit: Row, manual: bool) -> None:
        if not self._is_open(enrollment):
            return
        now, known = self.store.now, benefit["external_plan_id"]
        self.store.update("benefit", benefit, status="ENROLLMENT_CONFIRMED", submission_type="SELF_REPORTED", submitted_at=now,
                          self_report_type="CONFIRMED" if known and enrollment.worker.last_plan == known else "NEW_ENTRY",
                          is_plan_manually_entered=manual, external_plan_id=None if manual else known, enrollment_confirmed_at=now)  # fmt: skip
        self._close_window(enrollment)
        self._log(enrollment, "SUBMITTED", benefits=[benefit], submission="SELF_REPORTED")
        self._replace_older(enrollment)
        self._schedule_active(enrollment, [benefit])

    def child_turns_26(self, worker: Worker, child: Person) -> None:
        """The child leaves the plan at the end of this month. The others keep the plan, for a new price."""
        today = self.store.today
        effective = first_of_next_month(today)
        old = next((e for e in self._running(worker) if e.is_submitted and e.until >= effective), None)
        if effective.year != today.year or not self._may_choose(worker) or old is None or old.plan is None:
            return
        if all(member is not child for member, _ in old.covered):
            return
        new = self._new_period(worker, effective, end_of_month(today), old.row["type"], special=True)
        birthday = date(today.year, today.month, min(child.born.day, end_of_month(today).day))
        self._life_event_row(new, "OTHER", birthday, "Child turned 26")
        covered = [pair for pair in new.insured if any(pair[0] is member for member, _ in old.covered)]
        choice = self._same_plan(new, old.plan, covered) or self._pick_plan(new, covered)
        if choice is None:
            return
        new.plan, new.covered = choice[0], covered
        soon = self.store.now + timedelta(minutes=2)
        benefit = self._add_benefit(new, *choice, covered)
        if new.row["type"] == "REPORTING":
            manual = any(b["is_plan_manually_entered"] for b in old.benefits)
            self.store.schedule(soon, self._report, new, benefit, manual)
            return
        extras = [
            self._add_supplemental(new, b["benefit_type"], option, covered)
            for b in old.benefits
            for option in DENTAL + VISION
            if b["carrier_name"] == option[0]
        ]
        self.store.schedule(soon, self._submit, new, [benefit, *extras], "AUTOMATIC")

    # ------------------------------------------------------------------ after submitting
    def _submit(self, enrollment: Enrollment, chosen: list[Row], how: str) -> None:
        rng, store, worker = self.rng, self.store, enrollment.worker
        if not self._is_open(enrollment):
            return
        agent = rng.pick(worker.employer.agents)
        waiting = rng.chance(0.09)
        for benefit in chosen:
            medical = benefit["benefit_type"] == "MAJOR_MEDICAL"
            store.update(
                "benefit", benefit, status=("AWAITING_EMPLOYEE" if waiting else "READY_TO_APPLY") if medical else "AWAITING_MEDICAL",
                submission_type=how, is_impersonated=how in ("BY_AGENT", "BY_OPERATOR"), submitted_at=store.now,
                is_aor_confirmed_by_employee=rng.chance(0.9), enrollment_agent_id=agent["id"],
            )  # fmt: skip
        self._close_window(enrollment)
        self._log(enrollment, "SUBMITTED", benefits=chosen, submission=how, system=how == "AUTOMATIC")
        self._replace_older(enrollment)
        if waiting:
            tag = rng.pick(("PENDING_EMPLOYEE", "ADDRESS_ISSUE", "EMPLOYEE_UNRESPONSIVE"))
            store.update("onboarding_period", enrollment.row, enrollment_tags=[tag])
            self._log(enrollment, "ENROLLMENT_TAGS_APPLIED", system=True, tags=[tag])
        if rng.chance(0.12):
            self._log(enrollment, "ENROLLMENT_CALL_LOGGED", agent=agent, minutes=rng.integer(4, 38))
        day = store.today + timedelta(days=rng.integer(1, 4) + (4 if waiting else 0))
        store.schedule(rng.office_time(day), self._send_application, enrollment, chosen, agent)

    def _send_application(self, enrollment: Enrollment, chosen: list[Row], agent: Row) -> None:
        rng, store, worker = self.rng, self.store, enrollment.worker
        if enrollment.is_over:
            return
        method = rng.pick(
            ("ENROLL_CONNECT", "DEEPLINK", "MANUAL", "BULK_CSV", "SELF_ENROLLED"),
            (0.42, 0.22, 0.20, 0.08, 0.08),
        )
        if enrollment.row["enrollment_tags"]:
            self._log(
                enrollment, "ENROLLMENT_TAGS_REMOVED", system=True, tags=enrollment.row["enrollment_tags"]
            )
            store.update("onboarding_period", enrollment.row, enrollment_tags=[])
        for benefit in chosen:
            store.update(
                "benefit", benefit, status="CARRIER_APPLICATION_SENT", application_sent_at=store.now, application_submission_method=method,
                application_sent_by_first_name=agent["first_name"], application_sent_by_last_name=agent["last_name"],
            )  # fmt: skip
        medical = chosen[0]
        fails = rng.chance(0.015)
        application = store.insert(
            "carrier_application", id=rng.uuid(), benefit_id=medical["id"], employer_id=worker.employer.id, employee_id=worker.id,
            provider="ENROLL_CONNECT" if method == "ENROLL_CONNECT" else "DEEPLINK", application_id=f"APP-{self.count:06d}-{rng.uuid()[:6]}",
            is_synced_with_benefit=method == "ENROLL_CONNECT", status="PENDING_EFFECTUATION" if not fails else "SUBMISSION_FAILED",
            policy_status="PENDING_EFFECTUATION" if not fails else "SUBMISSION_FAILED", policy_status_updated_date=str(store.today),
            payment_status="UNPAID_BINDER", payment_status_updated_date=str(store.today), autopay_indicator=False,
            submitted_at=store.now,
        )  # fmt: skip
        enrollment.applications.append(application)
        self._log(enrollment, "APPLICATION_SENT", benefits=chosen, agent=agent, method=method)
        wait = rng.integer(2, 9) + (6 if fails else 0)
        if not fails and rng.chance(0.55):
            store.schedule(
                store.now + timedelta(hours=rng.integer(4, 30)), self._await_payment, enrollment, medical
            )
        store.schedule(
            rng.office_time(store.today + timedelta(days=wait)),
            self._confirm,
            enrollment,
            chosen,
            application,
            agent,
        )

    def _await_payment(self, enrollment: Enrollment, benefit: Row) -> None:
        if not enrollment.is_over:
            self.store.update(
                "benefit",
                benefit,
                status="AWAITING_PAYMENT",
                initial_premium_payment_status="NOT_SET_UP_BY_EMPLOYEE",
            )

    def _confirm(self, enrollment: Enrollment, chosen: list[Row], application: Row, agent: Row) -> None:
        rng, store = self.rng, self.store
        if enrollment.is_over:
            return
        by_employee = rng.chance(0.7)
        auto_pay = rng.chance(0.72)
        pay_day = rng.pick((1, 5, 10, 15, 25, None))  # None: the last day of the month
        for benefit in chosen:
            store.update(
                "benefit", benefit, status="ENROLLMENT_CONFIRMED", enrollment_confirmed_at=store.now, confirmed_by_first_name=agent["first_name"],
                confirmed_by_last_name=agent["last_name"], member_id=f"{rng.pick('ABCDEHKM')}{rng.integer(100_000_000, 999_999_999)}",
                initial_premium_payment_status="COMPLETED_BY_EMPLOYEE" if by_employee else "COMPLETED_BY_AGENT",
                auto_pay_status=("SET_UP_BY_EMPLOYEE" if by_employee else "SET_UP_BY_AGENT") if auto_pay else "NOT_SET_UP_BY_EMPLOYEE",
                monthly_auto_pay_date=pay_day if auto_pay else None, is_monthly_auto_pay_date_end_of_month=auto_pay and pay_day is None,
                is_carrier_special_requests_confirmed=True,
                is_state_exchange_special_requests_confirmed=benefit["plan_market"] == "ON_EXCHANGE",
                payment_method_override=rng.pick(("ACH", "CARD")) if rng.chance(0.2) else None,
            )  # fmt: skip
        store.update(
            "carrier_application", application, status="EFFECTUATED", policy_status="EFFECTUATED", policy_id=f"POL{rng.integer(10**8, 10**9 - 1)}",
            issuer_member_id=chosen[0]["member_id"], policy_status_updated_date=str(store.today), payment_status="PAID_BINDER",
            payment_status_updated_date=str(store.today), autopay_indicator=auto_pay, effectuated_at=store.now, is_synced_with_benefit=True,
        )  # fmt: skip
        self._log(
            enrollment, "INITIAL_PREMIUM_PAYMENT_COMPLETED", benefits=chosen[:1], system=not by_employee
        )
        self._log(enrollment, "ENROLLMENT_CONFIRMED", benefits=chosen, agent=agent)
        self._schedule_active(enrollment, chosen)

    def _schedule_active(self, enrollment: Enrollment, chosen: list[Row]) -> None:
        begins = self.store.midnight(enrollment.effective) + timedelta(hours=1)  # when old plans have ended
        self.store.schedule(
            max(begins, self.store.now + timedelta(hours=1)), self._start_coverage, enrollment, chosen
        )

    def _start_coverage(self, enrollment: Enrollment, chosen: list[Row]) -> None:
        if not enrollment.is_over:
            for benefit in chosen:
                self.store.update("benefit", benefit, status="ACTIVE")
            if enrollment.applications:
                self.store.update(
                    "carrier_application",
                    enrollment.applications[-1],
                    payment_status="PAID",
                    payment_status_updated_date=str(self.store.today),
                )

    # ------------------------------------------------------------------ the end
    def _replace_older(self, new: Enrollment) -> None:
        """Somebody decided again for the same year. What they had ends the day before the new start."""
        for old in self._older(new):
            self._end(old, new.effective - timedelta(days=1))

    def stop(self, worker: Worker, until: date) -> None:
        """Somebody leaves, or loses the allowance. Work on an application that isn't confirmed yet stops at once."""
        for enrollment in worker.enrollments:
            if not enrollment.is_over:
                self._close_window(enrollment)
                if enrollment.is_submitted and not enrollment.is_confirmed:
                    self._cancel(enrollment)
                else:
                    self._end(enrollment, until)

    def _end(self, enrollment: Enrollment, until: date) -> None:
        """Writes down the last day of coverage. The plan itself goes on until that day is over."""
        if until < enrollment.effective:
            self._cancel(enrollment)
        elif until < enrollment.until:
            self.store.update(
                "onboarding_period", enrollment.row, is_active=False, effective_until=str(until)
            )
            self._log_new_end(enrollment)
            midnight = self.store.midnight(until + timedelta(days=1))
            moment = max(midnight, self.store.now + timedelta(hours=1))
            self.store.schedule(moment, self._finish, enrollment)

    def _finish(self, enrollment: Enrollment) -> None:
        """The last day of coverage is over."""
        if enrollment.is_over:
            return
        if enrollment.is_submitted and not enrollment.is_confirmed:
            self._cancel(enrollment)
            return
        enrollment.is_over = True
        self._end_benefits(enrollment, "TERMINATED")

    def _cancel(self, enrollment: Enrollment) -> None:
        """The coverage never starts. The application shows that with a last day before the first one."""
        enrollment.is_over = True
        until = enrollment.effective - timedelta(days=1)
        self.store.update(
            "onboarding_period",
            enrollment.row,
            is_active=False,
            effective_until=str(until),
            enrollment_tags=[],
        )
        self._log_new_end(enrollment)
        self._end_benefits(enrollment, "CANCELLED")

    def _end_benefits(self, enrollment: Enrollment, how: str) -> None:
        store, day = self.store, str(enrollment.until)
        for benefit in enrollment.benefits:
            if benefit["status"] != "IN_CART":
                store.update("benefit", benefit, status="ENDED")
        for application in enrollment.applications:
            store.update("carrier_application", application, status=how, policy_status=how, payment_status=how,
                         terminated_at=store.now if how == "TERMINATED" else None, policy_status_updated_date=day,
                         payment_status_updated_date=day)  # fmt: skip

    def _log_new_end(self, enrollment: Enrollment) -> None:
        if enrollment.is_submitted:
            benefits = [b for b in enrollment.benefits if b["status"] != "IN_CART"]
            until = enrollment.row["effective_until"]
            self._log(
                enrollment, "EFFECTIVE_UNTIL_UPDATE", benefits=benefits, system=True, effective_until=until
            )

    # ------------------------------------------------------------------ the activity trail
    def _log(
        self, enrollment: Enrollment, activity: str, benefits: list[Row] | None = None, agent: Row | None = None, system: bool = False,
        submission: str | None = None, **details: object,
    ) -> None:  # fmt: skip
        worker, rng = enrollment.worker, self.rng
        who: dict[str, object] = {"performed_by_type": "SYSTEM"}
        if not system:
            person = agent or {
                "user_id": worker.user["id"],
                "email": worker.row["email"],
                **{k: worker.row[k] for k in ("first_name", "last_name")},
            }
            who = {"performed_by_type": "USER", "performed_by_id": person["user_id"], "performed_by_email": person["email"],
                   "performed_by_first_name": person["first_name"], "performed_by_last_name": person["last_name"]}  # fmt: skip
        self.store.insert(
            "enrollment_activity_log", id=rng.uuid(), onboarding_period_id=enrollment.row["id"], employee_id=worker.id,
            employer_id=worker.employer.id, benefit_ids=[b["id"] for b in benefits or ()], benefit_types=[b["benefit_type"] for b in benefits or ()],
            activity=activity, **who, submission_type=submission, is_impersonated=bool(agent), correlation_id=rng.uuid(),
            flow_id=f"enrollment-{enrollment.row['id'][:8]}", metadata=metadata(**details) if details else None,
        )  # fmt: skip


def household_premium(
    prices: np.ndarray, tobacco: np.ndarray, members: list[Person], start: date
) -> np.ndarray:
    """What each plan costs these people per month: the sum of a price per person (45 CFR 147.102).

    Of the *children* under 21 only the three oldest pay. Everybody else always does, also a parent of 20.
    From 21 on, people who smoke pay the tobacco price.
    """
    ages = [(min(65, age_on(m.born, start)), m) for m in members]
    young = sorted((age for age, m in ages if m.role == "CHILD" and age < 21), reverse=True)
    total = prices[:, young[:3]].sum(axis=1)
    for age, member in ages:
        if member.role != "CHILD" or age >= 21:
            total = total + (tobacco if member.is_smoker and age >= 21 else prices)[:, age]
    return total


def family_unit(household: list[Person]) -> str:
    partner = any(m.role in ("SPOUSE", "DOMESTIC_PARTNER") for m in household)
    children = any(m.role == "CHILD" for m in household)
    return {
        (False, False): "EMPLOYEE_ONLY",
        (True, False): "EMPLOYEE_SPOUSE",
        (False, True): "EMPLOYEE_CHILD",
        (True, True): "FAMILY",
    }[partner, children]


def invalid_npi(first_nine: int) -> int:
    """A provider number with a wrong check digit, so it can't belong to a real doctor."""
    digits = [8, 0, 8, 4, 0, *map(int, str(first_nine))]
    total = sum(d if i % 2 else (d * 2 - 9 if d > 4 else d * 2) for i, d in enumerate(reversed(digits)))
    check = (10 - total % 10) % 10
    return int(f"{first_nine}{(check + 3) % 10}")
