"""Puts the parts together and lets the calendar run."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from tools.data_generator import geography
from tools.data_generator.employees import Employees
from tools.data_generator.employers import Employers
from tools.data_generator.enrollment import Enrollments
from tools.data_generator.people import People
from tools.data_generator.plans import PlanFeed
from tools.data_generator.settings import HISTORY_START, ROOT, Random, Settings, at
from tools.data_generator.store import Store, read_columns


@dataclass
class World:
    settings: Settings
    geography: geography.Geography
    feed: PlanFeed
    store: Store
    employers: Employers
    employees: Employees
    enrollments: Enrollments


def simulate(settings: Settings, places: geography.Geography | None = None) -> World:
    """`places` replaces the real map, for tests that must run without downloads."""
    rng = Random(settings.seed)
    places = places or geography.load(
        ROOT / "data" / "public", settings.states, settings.zip_counties_per_state, rng
    )
    feed = PlanFeed(settings, places, rng)
    store = Store(read_columns(ROOT / "src/sources/hr/ddl/schema.sql"), settings.end)
    people = People(places, rng, settings.seed)
    employers = Employers(settings, store, people, rng)
    employees = Employees(settings, store, places, people, employers, rng)
    enrollments = Enrollments(settings, store, feed, employers, employees, rng)
    employees.enrollments = enrollments
    employers.on_ready = employees.staff
    employers.on_window = enrollments.watch

    launch = at(date(2025, 2, 3), 15)
    store.schedule(launch, employers.create_agencies)
    store.schedule(launch, enrollments.create_preference_options)
    store.now = launch
    employers.plan()
    employees.add_duplicates(max(1, settings.employees // 400))
    store.schedule(at(HISTORY_START, 6), employees.new_minimum_wage)
    store.schedule(store.midnight(date(2025, 3, 1)), employees.count_hours)
    store.run()
    return World(settings, places, feed, store, employers, employees, enrollments)
