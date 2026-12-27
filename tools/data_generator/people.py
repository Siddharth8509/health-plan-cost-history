"""People: names, ages, families and homes."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
from faker import Faker

from tools.data_generator.geography import AREA_CODES, Geography, Place
from tools.data_generator.settings import Random

CARE_LEVELS = ("ESSENTIAL", "MODERATE", "ABOVE_AVERAGE", "EXTENSIVE")


def age_on(birth: date, day: date) -> int:
    return day.year - birth.year - ((day.month, day.day) < (birth.month, birth.day))


def first_of_next_month(day: date) -> date:
    return date(day.year + day.month // 12, day.month % 12 + 1, 1)


def end_of_month(day: date) -> date:
    return date.fromordinal(first_of_next_month(day).toordinal() - 1)


def first_eligible_day(hired: date, waiting_days: int, employer_starts: date) -> date:
    """The first of the month after the waiting period, but not before the employer takes part.

    Nobody may wait more than 90 days (26 CFR 54.9815-2708). If that first of the month comes too late, it is the one
    before it, so "90 days" means in practice: the last first of the month within 90 days.
    """
    latest = (hired + timedelta(days=90)).replace(day=1)
    return max(min(first_of_next_month(hired + timedelta(days=waiting_days)), latest), employer_starts)


@dataclass
class Home:
    place: Place
    fields: dict[str, Any]
    address: str


@dataclass
class Person:
    first_name: str
    last_name: str
    gender: str
    born: date
    ssn: str
    is_smoker: bool
    citizenship: str
    care: str
    role: str = "EMPLOYEE"  # or SPOUSE, DOMESTIC_PARTNER, CHILD
    is_disabled: bool = False
    row: dict[str, Any] = field(default_factory=dict)  # the dependent row, for family members


class People:
    def __init__(self, geography: Geography, rng: Random, seed: int) -> None:
        self.geography = geography
        self.rng = rng
        self.fake = Faker("en_US")
        self.fake.seed_instance(seed)
        self._emails: dict[str, int] = {}
        self._ssn = 0
        self._coordinates = {
            state: np.array([(p.latitude, p.longitude) for p in places])
            for state, places in geography.by_state.items()
        }
        self._weights = {
            state: np.array([p.weight for p in places]) for state, places in geography.by_state.items()
        }

    # ------------------------------------------------------------------ identity
    def ssn(self) -> str:
        """Numbers starting with 666 are never issued, so none of these can belong to anyone."""
        self._ssn += 1
        scrambled = self._ssn * 7919 % 999_983
        return f"666-{scrambled // 10_000 % 99 + 1:02d}-{scrambled % 10_000:04d}"

    def phone(self, state: str) -> str:
        """555-01xx is reserved for fiction."""
        return f"{self.rng.pick(AREA_CODES[state])}-555-01{self.rng.integer(0, 99):02d}"

    def email(self, first: str, last: str, domain: str) -> str:
        name = "".join(c for c in f"{first}.{last}".lower() if c.isalpha() or c == ".")
        count = self._emails[f"{name}@{domain}"] = self._emails.get(f"{name}@{domain}", 0) + 1
        return f"{name}{count if count > 1 else ''}@{domain}"

    def person(
        self,
        born: date,
        today: date,
        last_name: str | None = None,
        gender: str | None = None,
        role: str = "EMPLOYEE",
    ) -> Person:
        gender = gender or self.rng.pick(("MALE", "FEMALE"))
        age = age_on(born, today)
        first = self.fake.first_name_male() if gender == "MALE" else self.fake.first_name_female()
        return Person(
            first_name=first,
            last_name=last_name or self.fake.last_name(),
            gender=gender,
            born=born,
            ssn=self.ssn(),
            is_smoker=age >= 18 and self.rng.chance(0.11),
            citizenship=self.rng.pick(("US_CITIZEN", "RESIDENT_ALIEN", "OTHER"), (0.93, 0.055, 0.015)),
            care=self.care_level(age),
            role=role,
            is_disabled=self.rng.chance(0.012),
        )

    def care_level(self, age: int) -> str:
        """Older people expect to need more care."""
        old = min(1.0, max(0.0, (age - 25) / 40))
        weights = (0.50 - 0.28 * old, 0.35 - 0.02 * old, 0.11 + 0.17 * old, 0.04 + 0.13 * old)
        return self.rng.pick(CARE_LEVELS, weights)

    def working_age(self, today: date) -> date:
        """Between 19 and 72. Whoever falls outside is drawn again. Moved to the limit, they would all be 19."""
        age = 0.0
        while not 19 <= age < 73:
            age = float(self.rng.np.normal(41, 12.3))
        return date.fromordinal(today.toordinal() - math.ceil(age * 365.25))

    # ------------------------------------------------------------------ families
    def family(self, person: Person, today: date) -> list[Person]:
        """About half of employees have dependents on file. Ages fit together."""
        rng, age, family = self.rng, age_on(person.born, today), []
        if not rng.chance(0.50):
            return family
        partner = {0: 0.25, 1: 0.55, 2: 0.70, 3: 0.72, 4: 0.80}[min(4, max(0, (age - 20) // 10))]
        if rng.chance(partner):
            family.append(self.partner(person, today, "SPOUSE" if rng.chance(0.93) else "DOMESTIC_PARTNER"))
        mean = 0.4 if age < 25 else 1.2 if age < 35 else 1.7 if age < 50 else 0.7 if age < 60 else 0.1
        for _ in range(min(4, int(rng.np.poisson(mean)))):
            family.append(self.child(person, today, rng.integer(0, max(0, min(25, age - 20)))))
        return family

    def partner(self, person: Person, today: date, role: str) -> Person:
        age = 0
        while age < 19:
            age = age_on(person.born, today) + round(float(self.rng.np.normal(0, 3)))
        born = date.fromordinal(today.toordinal() - math.ceil(age * 365.25) - self.rng.integer(0, 364))
        same = 0.04
        other = {"MALE": "FEMALE", "FEMALE": "MALE"}[person.gender]
        gender = person.gender if self.rng.chance(same) else other
        shared = person.last_name if role == "SPOUSE" and self.rng.chance(0.82) else None
        return self.person(born, today, shared, gender, role)

    def child(self, person: Person, today: date, age: int) -> Person:
        born = date.fromordinal(today.toordinal() - int(age * 365.25) - self.rng.integer(1, 360))
        surname = person.last_name if self.rng.chance(0.93) else None
        return self.person(born, today, surname, role="CHILD")

    # ------------------------------------------------------------------ homes
    def place_near(self, centre: Place, spread: float = 0.35) -> Place:
        """Most people live close to work: nearby places are likelier, weighted by population."""
        places = self.geography.by_state[centre.state]
        distance = ((self._coordinates[centre.state] - (centre.latitude, centre.longitude)) ** 2).sum(
            1
        ) ** 0.5
        weights = self._weights[centre.state] * np.exp(-distance / spread)
        return self.rng.pick(places, weights)

    def place_in(self, state: str) -> Place:
        return self.rng.pick(self.geography.by_state[state], self._weights[state])

    def home(self, place: Place, moment: datetime) -> Home:
        rng = self.rng
        number, street = str(rng.integer(100, 19_999)), self.fake.street_name()
        unit = f"Apt {rng.integer(1, 420)}" if rng.chance(0.28) else None
        parts = [f"{number} {street}", unit, place.city, f"{place.state} {place.zip_code}"]
        neighbours = [
            p.fips_code for p in self.geography.by_state[place.state] if p.fips_code != place.fips_code
        ]
        # The geocoder sometimes places an address just across the county line.
        geocoded = rng.pick(neighbours) if neighbours and rng.chance(0.006) else place.fips_code
        fields = {
            "state": place.state,
            "zip_code": place.zip_code,
            "fips_code": place.fips_code,
            "rating_area": place.rating_area,
            "locality": place.city,
            "street_name": street,
            "street_number": number,
            "subpremise": unit,
            "latitude": round(place.latitude + float(rng.np.normal(0, 0.012)), 6),
            "longitude": round(place.longitude + float(rng.np.normal(0, 0.012)), 6),
            "county_resolution_source": rng.pick(
                ("US_CENSUS", "GEOCODER", "DB_AUTO", "DB_USER"), (0.62, 0.22, 0.12, 0.04)
            )
            if geocoded == place.fips_code
            else "MANUAL_OVERRIDE",
            "geocoded_fips_code": geocoded,
            "address_resolved_at": moment,
        }
        return Home(place, fields, ", ".join(p for p in parts if p))
