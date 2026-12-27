"""Employers: who they are, how they group their staff, what they pay towards a plan, and when people can enroll."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np

from tools.data_generator.geography import Place
from tools.data_generator.people import People
from tools.data_generator.plans import AGE_CURVE, KFF_TARGETS
from tools.data_generator.reference_lists import (
    BROKERS,
    COMPANY_WORDS,
    HR_SYSTEMS,
    INDUSTRIES,
    OWNERS,
    PARTNERS,
    RESPONSIBILITIES,
    WAITING_DAYS,
    Industry,
)
from tools.data_generator.settings import Random, Settings
from tools.data_generator.store import Row, Store

FAMILY_UNITS = ("EMPLOYEE_ONLY", "EMPLOYEE_SPOUSE", "EMPLOYEE_CHILD", "FAMILY")
AGE_BANDS = ((0, 29), (30, 39), (40, 49), (50, 59), (60, 120))


@dataclass
class Employer:
    row: Row
    industry: Industry
    centre: Place
    size: int  # employees over the whole period
    created: datetime
    founded: date
    first_effective: date
    waiting_days: int
    grouping: str  # how employees are divided into classes
    has_labels: bool  # the employer has words of its own for kinds of jobs
    banded: bool  # allowance rises with age
    generosity: float
    class_factor: dict[str, float]
    pays_part_time: float  # compared with full-time; 0 is no allowance at all
    review_month: int
    domain: str
    is_demo: bool = False
    enrollment_team: str | None = None
    agents: list[Row] = field(default_factory=list)
    hours: list[int] = field(default_factory=list)  # of all staff, on the first of each month of this year
    sub_entities: list[str] = field(default_factory=list)
    sub_entities_2: list[str] = field(default_factory=list)
    items: dict[int, dict[tuple[str, int, str], Row]] = field(default_factory=dict)
    periods: dict[int, Row] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return self.row["id"]


class Employers:
    def __init__(self, settings: Settings, store: Store, people: People, rng: Random) -> None:
        self.settings = settings
        self.store = store
        self.people = people
        self.rng = rng
        self.all: list[Employer] = []
        self.csm_users: list[Row] = []
        self.producers: list[tuple[Row, list[Row]]] = []
        self.teams: list[tuple[Row, list[Row]]] = []
        self.partners: list[Row] = []
        # The simulation connects these: what to do when a company is ready for staff, and when a window is set.
        self.on_ready: Callable[[Employer], None] = lambda employer: None
        self.on_window: Callable[[Employer, int], None] = lambda employer, year: None

    # ------------------------------------------------------------------ users and agencies
    def create_agencies(self) -> None:
        rng = self.rng
        platform = rng.uuid()
        for _ in range(8 if self.settings.employers > 20 else 2):
            self.csm_users.append(self.user(platform, "platform.example"))
        small = self.settings.employers <= 20
        for name in BROKERS[: 3 if small else None]:
            self.producers.append(self._agency(name, "PRODUCER", rng.integer(2, 4)))
        for name in ("Enrollment Team East", "Enrollment Team West", "Enrollment Team Spanish")[
            : 1 if small else None
        ]:
            self.teams.append(self._agency(name, "ENROLLMENT_TEAM", rng.integer(4, 7)))
        self.partners = [self._agency(name, "PARTNER", 2)[0] for name in PARTNERS]

    def _agency(self, name: str, kind: str, agents: int) -> tuple[Row, list[Row]]:
        rng, store = self.rng, self.store
        domain = "".join(c for c in name.lower() if c.isalpha()) + ".example"
        state = rng.pick(self.settings.states)
        home = self.people.home(self.people.place_in(state), store.now)
        lead = f"{self.people.fake.first_name()} {self.people.fake.last_name()}"
        agency = store.insert(
            "agency", id=rng.uuid(), name=name, legal_name=f"{name}, LLC", type=kind, contact_email=f"hello@{domain}",
            notification_emails=[f"alerts@{domain}", f"operations@{domain}"], business_address=home.address,
            phone_number=self.people.phone(state), npn=str(rng.integer(10_000_000, 19_999_999)), main_agent_full_name=lead,
            main_agent_npn=str(rng.integer(10_000_000, 19_999_999)), logo_url=f"https://static.{domain}/logo.png",
        )  # fmt: skip
        members = []
        for i in range(agents):
            user = self.user(agency["id"], domain)
            members.append(
                store.insert(
                    "agent", id=rng.uuid(), user_id=user["id"], first_name=user["first_name"], last_name=user["last_name"],
                    access_level="ADMIN" if i == 0 else rng.pick(("STANDARD", "ACCOUNT_MANAGEMENT"), (0.7, 0.3)),
                    email=user["email"], agency_id=agency["id"],
                )
            )  # fmt: skip
        return agency, members

    def user(
        self, tenant: str, domain: str, first: str | None = None, last: str | None = None, **extra: Any
    ) -> Row:
        first = first or self.people.fake.first_name()
        last = last or self.people.fake.last_name()
        values = {
            "id": self.rng.uuid(), "tenant_id": tenant, "first_name": first, "last_name": last,
            "email": self.people.email(first, last, domain), "status": "ACTIVATED",
            "phone_number": self.people.phone(self.rng.pick(self.settings.states)),
        }  # fmt: skip
        values["profile_picture_url"] = (
            f"https://static.{domain}/people/{values['id'][:8]}.jpg" if self.rng.chance(0.2) else None
        )
        return self.store.insert("user", **{**values, **extra})

    # ------------------------------------------------------------------ the list of employers
    def plan(self) -> None:
        """Decide sizes and start dates, and put every employer's creation on the calendar."""
        rng, total = self.rng, self.settings.employers
        prospects = max(1, total * 8 // 150)
        demos = max(1, total * 3 // 150)
        regular = total - prospects - demos
        sizes = np.sort(np.exp(rng.np.normal(3.6, 1.05, regular)))[::-1]
        demo_people = 12 * demos if self.settings.employees > 1000 else 4 * demos
        sizes = np.maximum(3, np.round(sizes / sizes.sum() * (self.settings.employees - demo_people))).astype(
            int
        )
        sizes[0] += self.settings.employees - demo_people - int(sizes.sum())
        starts = self._start_dates(regular)
        words = rng.sample(COMPANY_WORDS, len(COMPANY_WORDS))
        for i, size in enumerate(sizes):
            self._schedule_employer(i, int(size), starts[i], words, "regular")
        for i in range(demos):
            self._schedule_employer(regular + i, demo_people // demos, date(2026, 1, 1), words, "demo")
        for i in range(prospects):
            start = date(2027, 1, 1) if i % 2 == 0 else date(2027, rng.integer(3, 9), 1)
            self._schedule_employer(regular + demos + i, 0, start, words, "prospect")

    def _start_dates(self, count: int) -> list[date]:
        """Most employers start in January 2026. Later ones are small, so they sit at the end of the list."""
        late = [
            *[date(2026, 4, 1)] * round(count * 0.03), *[date(2026, 7, 1)] * round(count * 0.05),
            *[date(2026, 10, 1)] * round(count * 0.02), *[date(2027, 1, 1)] * round(count * 0.09),
            *[date(2027, 2, 1)] * max(1, round(count * 0.05)),
        ]  # fmt: skip
        late = self.rng.sample(late, len(late))
        spread = [date(2026, 1, 1)] * (count - len(late)) + late
        # Swap some late starters into the middle of the list, so they are not all tiny.
        for i in range(count - len(late), count):
            if self.rng.chance(0.5):
                j = self.rng.integer(count // 6, count - 1)
                spread[i], spread[j] = spread[j], spread[i]
        return spread

    def _schedule_employer(self, number: int, size: int, start: date, words: list[str], kind: str) -> None:
        rng = self.rng
        lead = (
            rng.integer(75, 260)
            if start == date(2026, 1, 1)
            else rng.integer(95, 120)
            if start.year == 2027
            else rng.integer(70, 100)
        )
        created = (
            min(start - timedelta(days=lead), date(2025, 10, 6))
            if start.year == 2026 and start.month == 1
            else start - timedelta(days=lead)
        )
        if kind == "prospect":
            created = rng.day_between(date(2026, 3, 1), self.settings.end_date - timedelta(days=20))
        self.store.schedule(
            rng.office_time(created), self._create, number, size, start, words[number % len(words)], kind
        )

    def _create(self, number: int, size: int, start: date, word: str, kind: str) -> None:
        rng, store, people = self.rng, self.store, self.people
        industry = rng.pick(INDUSTRIES, [i.weight for i in INDUSTRIES])
        state = (
            self.settings.states[number % len(self.settings.states)]
            if number < 8
            else rng.pick(self.settings.states)
        )
        centre = people.place_in(state)
        name = self._name(word, industry)
        if kind == "demo":
            name = ("Demo Company", "Sales Demo Inc", "Training Sandbox")[number % 3]
        domain = "".join(c for c in name.lower() if c.isalnum())[:28] + ".example"
        home = people.home(centre, store.now)
        producer, producer_agents = rng.pick(self.producers)
        waiting = rng.pick(("NONE", "THIRTY_DAYS", "SIXTY_DAYS", "NINETY_DAYS"), (0.25, 0.42, 0.24, 0.09))
        prospect = kind == "prospect"
        non_profit = industry.naics.startswith("813")
        years = rng.integer(1 if size < 30 else 5, 45)
        manager = rng.pick(self.csm_users)
        row = store.insert(
            "employer", id=rng.uuid(), name=name, legal_name=f"{name}, {'Inc.' if non_profit else rng.pick(('LLC', 'Inc.'))}",
            business_entity_type="NON_PROFIT_ORGANIZATION" if non_profit else rng.pick(
                ("LIMITED_LIABILITY_CORPORATION", "S_CORPORATION", "C_CORPORATION", "PARTNERSHIP"), (0.5, 0.25, 0.2, 0.05)),
            address=home.address, mailing_address=home.address if rng.chance(0.8) else f"PO Box {rng.integer(10, 9999)}, {centre.city}, {state} {centre.zip_code}",
            zip_code=centre.zip_code, state=state, phone=people.phone(state), logo_url=f"https://static.{domain}/logo.png",
            payroll_cycle=rng.pick(("BIWEEKLY", "SEMI_MONTHLY", "WEEKLY", "MONTHLY"), (0.52, 0.24, 0.18, 0.06)),
            hris_provider=rng.pick(HR_SYSTEMS), tax_id_type="EIN", tax_id=f"00-{rng.integer(1_000_000, 9_999_999)}",
            waiting_period=waiting,
            signup_status="PROSPECT" if prospect else "DRAFT", is_demo=kind == "demo" and name != "Training Sandbox", is_payroll_sync_on=False,
            is_partners_hub_on=rng.chance(0.9), is_employment_sync_on=False,
            prospect_transition_time=("JANUARY" if start.month == 1 else "MID_YEAR") if prospect else None,
            prospect_coverage_start_date=str(start) if prospect else None, crm_record_id=str(rng.integer(10**9, 10**10 - 1)),
            partner_agency_id=rng.pick(self.partners)["id"] if rng.chance(0.2) else None, producer_id=producer["id"],
            cc_email_list=[f"benefits@{domain}"] if rng.chance(0.4) else [],
            producer_agent_id=rng.pick(producer_agents)["id"], csm_user_id=manager["id"],
            invitation_link=f"https://app.platform.example/join/{rng.uuid()[:8]}",
            consultation_link=consultation_link(manager), monthly_sep_deadline=rng.pick((15, 20, 25)),
            is_monthly_sep_deadline_end_of_month=rng.chance(0.2), estimated_employees=max(5, round(size * rng.uniform(0.8, 1.2))) if size else rng.integer(8, 120),
            estimated_participation_rate=rng.pick((60, 70, 75, 80, 90)), naics_code=industry.naics,
            website_url=f"https://www.{domain}", state_of_incorporation=rng.pick((state, "DE"), (0.8, 0.2)),
            years_in_business=years,
            enrollment_team_responsibilities=rng.pick([r for r, _ in RESPONSIBILITIES], [w for _, w in RESPONSIBILITIES]),
        )  # fmt: skip
        groupings = ("one", "pay", "hours", "both", "state", "region", "label")
        grouping = rng.pick(groupings, (0.19, 0.20, 0.16, 0.21, 0.09, 0.07, 0.08)) if size > 8 else "one"
        employer = Employer(
            row=row, industry=industry, centre=centre, size=size, created=store.now,
            founded=store.today - timedelta(days=round(years * 365.25)), first_effective=start,
            waiting_days=WAITING_DAYS[waiting],
            grouping=grouping, has_labels=grouping == "label" or rng.chance(0.2),
            banded=rng.chance(0.55), generosity=rng.uniform(0.42, 1.02), class_factor={},
            pays_part_time=0.0 if rng.chance(0.45) else rng.uniform(0.45, 0.8), review_month=rng.pick((1, 2, 3, 4, 7, 10), (3, 1, 2, 3, 2, 1)), domain=domain, is_demo=kind == "demo",
        )  # fmt: skip
        self.all.append(employer)
        self._contacts(employer)
        if prospect:
            if rng.chance(0.4):
                store.schedule(
                    store.now + timedelta(days=rng.integer(8, 30)),
                    lambda e=row: store.update("employer", e, signup_status="DRAFT"),
                )
            return
        team, employer.agents = rng.pick(self.teams)
        employer.enrollment_team = team["id"]
        day = store.today
        store.schedule(rng.office_time(day + timedelta(days=rng.integer(2, 6))), self._sign, employer)
        store.schedule(rng.office_time(day + timedelta(days=rng.integer(7, 14))), self._set_up, employer)

    def _name(self, word: str, industry: Industry) -> str:
        """A name that fits the kind of company and that no other one has. Churches and schools have no sons."""
        rng, used = self.rng, {e.row["name"] for e in self.all}
        while True:
            by_owner = industry.named_after != "place" and rng.chance(0.4)
            first = rng.pick(OWNERS) if by_owner else word
            if by_owner and industry.named_after == "family" and rng.chance(0.3):
                first += " & Sons"
            name = f"{first} {rng.pick(industry.names)}"
            if name not in used:
                return name
            word = rng.pick(COMPANY_WORDS)

    def _contacts(self, employer: Employer) -> None:
        rng, people = self.rng, self.people
        for kind in ("HR", "FINANCE", "LEGAL", "ONBOARDING")[: rng.integer(2, 4)]:
            first, last = people.fake.first_name(), people.fake.last_name()
            is_admin = kind == "HR"
            if is_admin:
                self.user(employer.id, employer.domain, first, last)
            self.store.insert(
                "employer_contacts", id=rng.uuid(), employer_id=employer.id, type=kind, first_name=first, last_name=last,
                phone=people.phone(employer.centre.state), email=people.email(first, last, employer.domain), is_admin=is_admin,
            )  # fmt: skip

    def _sign(self, employer: Employer) -> None:
        self.store.update(
            "employer", employer.row, signup_status="IN_SETUP", agreement_signed_date=str(self.store.today),
            is_payroll_sync_on=employer.row["hris_provider"] is not None and self.rng.chance(0.5),
            is_employment_sync_on=employer.row["hris_provider"] is not None and self.rng.chance(0.4),
        )  # fmt: skip

    def _set_up(self, employer: Employer) -> None:
        rng, store = self.rng, self.store
        if employer.size >= 40:
            for name in rng.sample(
                (
                    "Main Office",
                    "North Location",
                    "South Location",
                    "East Location",
                    "Warehouse",
                    "Field Crew",
                ),
                rng.integer(2, 4),
            ):
                employer.sub_entities.append(
                    store.insert("sub_entity", id=rng.uuid(), name=name, employer_id=employer.id)["id"]
                )
        if employer.size >= 120:
            for name in rng.sample(("Operations", "Administration", "Sales", "Service"), rng.integer(2, 3)):
                employer.sub_entities_2.append(
                    store.insert("sub_entity_2", id=rng.uuid(), name=name, employer_id=employer.id)["id"]
                )
        self.open_year(employer, employer.first_effective)
        self.on_ready(employer)
        store.schedule(
            store.now + timedelta(days=rng.integer(5, 12)),
            lambda: store.update("employer", employer.row, signup_status="ACTIVE"),
        )
        if employer.first_effective.year == 2026:
            store.schedule(
                rng.office_time(rng.day_between(date(2026, 10, 2), date(2026, 10, 14))),
                self.open_year,
                employer,
                date(2027, 1, 1),
            )
            for month, chance in ((7, 0.16), (4, 0.05)):
                if rng.chance(chance) and date(2026, month, 1) > store.today:
                    store.schedule(rng.office_time(date(2026, month, 1)), self._raise_allowances, employer)
        first, last = max(date(2026, 2, 1), store.today + timedelta(days=20)), date(2026, 11, 20)
        if rng.chance(0.15) and first < last:
            store.schedule(rng.office_time(rng.day_between(first, last)), self._new_manager, employer)

    def _new_manager(self, employer: Employer) -> None:
        manager = self.rng.pick(self.csm_users)
        self.store.update(
            "employer", employer.row, csm_user_id=manager["id"], consultation_link=consultation_link(manager)
        )

    # ------------------------------------------------------------------ classes, allowances and the enrollment window
    def label(self, employer: Employer, wage_type: str) -> str | None:
        """The kind of job in the employer's own words. Most employers have no words for it."""
        if not employer.has_labels:
            return None
        if wage_type == "HOURLY":
            return "Operations"
        return "Management" if self.rng.chance(0.25) else "Office"

    def class_name(
        self,
        employer: Employer,
        wage_type: str,
        employment_type: str,
        label: str | None,
        home: Mapping[str, Any],
    ) -> str:
        hours = "Full-Time" if employment_type == "FULL_TIME" else "Part-Time"
        pay = "Salaried" if wage_type == "SALARY" else "Hourly"
        return {
            "one": "All Employees", "pay": pay, "hours": hours,
            "both": f"{hours} {pay}" if hours == "Full-Time" else hours, "state": f"{hours} - {home['state']}",
            "region": "Home Region" if home["rating_area"] == employer.centre.rating_area else "Other Regions",
            "label": f"{label} Staff",
        }[employer.grouping]  # fmt: skip

    def _classes(self, employer: Employer) -> list[dict[str, Any]]:
        if employer.grouping == "label":
            anybody = {"employment_type": None, "wage_type": None, "state": None}
            return [{"class_name": f"{label} Staff", "custom_class_category": label, **anybody}
                    for label in ("Management", "Office", "Operations")]  # fmt: skip
        fixed = {
            "one": [("All Employees", None, None, None)],
            "pay": [("Salaried", None, "SALARY", None), ("Hourly", None, "HOURLY", None)],
            "hours": [("Full-Time", "FULL_TIME", None, None), ("Part-Time", "PART_TIME", None, None)],
            "both": [("Full-Time Salaried", "FULL_TIME", "SALARY", None), ("Full-Time Hourly", "FULL_TIME", "HOURLY", None),
                     ("Part-Time", "PART_TIME", None, None)],
            "state": [(f"{h} - {s}", t, None, s) for s in self.settings.states
                      for h, t in (("Full-Time", "FULL_TIME"), ("Part-Time", "PART_TIME"))],
            "region": [("Home Region", None, None, employer.centre.state), ("Other Regions", None, None, None)],
        }[employer.grouping]  # fmt: skip
        return [{"class_name": n, "custom_class_category": None, "employment_type": e, "wage_type": w, "state": s}
                for n, e, w, s in fixed]  # fmt: skip

    def open_year(self, employer: Employer, effective: date) -> None:
        rng, store, year = self.rng, self.store, effective.year
        definition = store.insert("class_definition", id=rng.uuid(), employer_id=employer.id, year=year)
        model = store.insert(
            "allowance_model",
            id=rng.uuid(),
            employer_id=employer.id,
            year=year,
            use_excess_stipend=rng.chance(0.35),
        )
        if year == 2027:
            employer.generosity *= rng.uniform(0.98, 1.06)
        base_price = KFF_TARGETS[employer.centre.state, year][1]
        items: dict[tuple[str, int, str], Row] = {}
        for group in self._classes(employer):
            store.insert(
                "class_definition_item", id=rng.uuid(), class_definition_id=definition["id"], employer_id=employer.id, **group,
                rating_area=employer.centre.rating_area if group["class_name"] == "Home Region" else None,
            )  # fmt: skip
            name = group["class_name"]
            if name not in employer.class_factor:
                less = employer.pays_part_time if group["employment_type"] == "PART_TIME" else 1.0
                gets_more = group["wage_type"] == "SALARY" or group["custom_class_category"] == "Management"
                employer.class_factor[name] = less * (rng.uniform(1.0, 1.15) if gets_more else 1.0)
            if not self.has_allowance(employer, name):
                continue  # the class exists, but the allowance model says nothing about it
            for low, high in AGE_BANDS if employer.banded else ((0, 120),):
                middle = min(64, (max(low, 21) + min(high, 64)) // 2) if employer.banded else 42
                for unit, factor in zip(FAMILY_UNITS, (1.0, 1.75, 1.5, 2.2), strict=True):
                    amount = (
                        base_price
                        * AGE_CURVE[middle]
                        / AGE_CURVE[40]
                        * employer.generosity
                        * employer.class_factor[name]
                        * factor
                    )
                    items[name, low, unit] = store.insert(
                        "allowance_model_item", id=rng.uuid(), employer_id=employer.id, allowance_model_id=model["id"],
                        age_from=low, age_to=high, stipend=int(round(amount / 5) * 5), **{"class": name}, family_unit=unit,
                        number_of_dependents={"EMPLOYEE_ONLY": 0, "EMPLOYEE_SPOUSE": 1}.get(unit),
                    )  # fmt: skip
        employer.items[year] = items
        self._open_window(employer, effective)

    def _open_window(self, employer: Employer, effective: date) -> None:
        rng = self.rng
        if effective.month == 1:
            opens = date(effective.year - 1, 11, rng.pick((1, 3, 5, 10, 12, 17), (4, 3, 2, 3, 1, 1)))
            closes = min(opens + timedelta(days=rng.pick((14, 21, 25, 30))), date(effective.year - 1, 12, 15))
        elif effective == date(2027, 2, 1):  # still open when the generated history ends
            opens, closes = date(2026, 12, rng.integer(1, 7)), date(2027, 1, rng.integer(10, 18))
        else:
            opens = effective - timedelta(days=rng.integer(38, 45))
            closes = effective - timedelta(days=rng.integer(12, 18))
        monthly = employer.size * 0.6 * 450
        employer.periods[effective.year] = self.store.insert(
            "open_enrollment_period", id=rng.uuid(), employer_id=employer.id, effective_from=str(effective),
            effective_until=f"{effective.year}-12-31", onboarding_from=str(opens), onboarding_until=str(closes),
            payment_method=rng.pick(("PLATFORM_PAY", "SELF_PAY"), (0.7, 0.3)), initial_draw_amount=float(round(monthly / 100) * 100),
            initial_draw_date=str(effective - timedelta(days=12)), reserve_amount=float(round(monthly * 0.5 / 100) * 100),
            threshold_amount=float(round(monthly * 0.2 / 100) * 100), is_aor_changed=rng.chance(0.1),
            is_domestic_partner_allowed=rng.chance(0.92), is_dental_enabled=rng.chance(0.55), is_vision_enabled=rng.chance(0.5),
            is_qme_enabled=rng.chance(0.2),
        )  # fmt: skip
        self.on_window(employer, effective.year)

    def _raise_allowances(self, employer: Employer) -> None:
        """Some employers change what they pay in the middle of the year. Report 2 must use the right amount per month."""
        factor = self.rng.uniform(1.05, 1.15)
        for item in employer.items.get(2026, {}).values():
            self.store.update(
                "allowance_model_item", item, stipend=int(round(item["stipend"] * factor / 5) * 5)
            )

    # ------------------------------------------------------------------ questions other modules ask
    def has_allowance(self, employer: Employer, class_name: str) -> bool:
        """Many employers offer nothing to part-time staff. The law allows that."""
        return employer.class_factor.get(class_name, 0) > 0

    def allowance(self, employer: Employer, year: int, class_name: str, age: int, unit: str) -> int:
        items = employer.items[year]
        low = next(low for low, high in AGE_BANDS if low <= age <= high) if employer.banded else 0
        return items[class_name, low, unit]["stipend"]


def consultation_link(manager: Row) -> str:
    """A call goes into the calendar of the employer's own account manager."""
    return f"https://meet.platform.example/{manager['first_name']}-{manager['last_name']}".lower()


def metadata(**values: Any) -> str:
    """JSON the way the application stores it."""
    return json.dumps(values, default=str, sort_keys=True)
