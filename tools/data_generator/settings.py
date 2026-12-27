"""Settings of the generator, and random helpers that give the same result on every run."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import yaml

from src.utils.settings import BUSINESS_TIME_ZONE

ROOT = Path(__file__).resolve().parents[2]
PLAN_YEARS = (2026, 2027)
HISTORY_START = date(2026, 1, 1)
CORRECTION_DATE = date(2026, 6, 1)
DELIVERY_DATES = {2026: date(2025, 10, 15), 2027: date(2026, 10, 15)}
MARITAL_STATUS_ADDED = date(2026, 9, 1)
TIME_ZONES = {"AZ": "America/Phoenix", "GA": "America/New_York", "OH": "America/New_York", "TX": "America/Chicago"}  # fmt: skip
# Days on which offices are closed. The day after Thanksgiving is one of them.
HOLIDAYS = frozenset(
    date.fromisoformat(d)
    for d in ("2025-05-26", "2025-07-04", "2025-09-01", "2025-11-27", "2025-11-28", "2025-12-25", "2026-01-01",
              "2026-05-25", "2026-07-03", "2026-09-07", "2026-11-26", "2026-11-27", "2026-12-25", "2027-01-01")
)  # fmt: skip


@dataclass(frozen=True)
class Settings:
    seed: int
    end_date: date
    states: tuple[str, ...]
    zip_counties_per_state: int
    plans_per_state_year: int
    employers: int
    employees: int

    @classmethod
    def read(cls, path: Path) -> Settings:
        raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
        raw["states"] = tuple(raw["states"])
        settings = cls(**raw)
        if settings.end_date >= datetime.now(timezone.utc).date():
            raise ValueError(
                "end_date must be in the past: a generated change could otherwise beat a real one"
            )
        return settings

    @property
    def end(self) -> datetime:
        return at(self.end_date + timedelta(days=1), 0)


def at(day: date, hour: float = 0) -> datetime:
    """A moment on a day, in UTC."""
    return datetime.combine(day, time(), timezone.utc) + timedelta(seconds=round(hour * 3600))


def on_the_wall(day: date, hour: float, zone: str) -> datetime:
    """The moment at which a clock in that time zone shows this hour."""
    midnight = datetime.combine(day, time(), ZoneInfo(zone))
    return (midnight + timedelta(seconds=round(hour * 3600))).astimezone(timezone.utc)


def is_day_off(day: date) -> bool:
    return day.weekday() >= 5 or day in HOLIDAYS


def working_day(day: date, step: int = 1) -> date:
    """This day, or the first one after it on which offices are open. With a step of -1: the last one before it."""
    while is_day_off(day):
        day += timedelta(days=step)
    return day


class Random:
    """One seeded source of chance, with the shapes this data needs."""

    def __init__(self, seed: int) -> None:
        self.np = np.random.default_rng(seed)

    def uuid(self) -> str:
        return str(uuid.UUID(bytes=self.np.bytes(16), version=4))

    def chance(self, probability: float) -> bool:
        return bool(self.np.random() < probability)

    def integer(self, low: int, high: int) -> int:
        """Both ends included."""
        return int(self.np.integers(low, high + 1))

    def uniform(self, low: float, high: float) -> float:
        return float(self.np.uniform(low, high))

    def pick(self, options: Any, weights: Any = None) -> Any:
        options = list(options)
        if weights is None:
            return options[int(self.np.integers(0, len(options)))]
        w = np.asarray(list(weights), dtype=float)
        return options[
            int(
                np.searchsorted(np.cumsum(w / w.sum()), self.np.random(), side="right").clip(
                    0, len(options) - 1
                )
            )
        ]

    def sample(self, options: Any, count: int) -> list[Any]:
        options = list(options)
        return [
            options[i] for i in self.np.choice(len(options), size=min(count, len(options)), replace=False)
        ]

    def day_between(self, first: date, last: date) -> date:
        return first + timedelta(days=self.integer(0, max(0, (last - first).days)))

    def office_time(self, day: date) -> datetime:
        """Between 8:00 and 18:00 US Central, on a working day. Work of Saturday waits for Monday, of Sunday for Tuesday."""
        if day.weekday() >= 5:
            day += timedelta(days=2)
        moment = on_the_wall(working_day(day), 8 + float(self.np.beta(2, 2.2)) * 10, BUSINESS_TIME_ZONE)
        return moment + timedelta(milliseconds=self.integer(0, 999))

    def personal_time(self, day: date, state: str) -> datetime:
        """When employees look after their own things: the lunch break and the evening, by the clock where they live."""
        lunch, evening, any_hour = self.np.normal(12.4, 0.7), self.np.normal(19.5, 1.7), self.uniform(7, 22)
        if is_day_off(day):
            hour = self.np.normal(14.5, 3.0)
        else:
            hour = self.pick((lunch, evening, any_hour), (0.33, 0.45, 0.22))
        if not 6 <= hour < 23.5:
            hour = any_hour
        return on_the_wall(day, float(hour), TIME_ZONES[state]) + timedelta(milliseconds=self.integer(0, 999))

    def own_day(self, day: date) -> date:
        """Most of what could happen on a day off waits for a working day."""
        while is_day_off(day) and self.chance(0.6):
            day += timedelta(days=1)
        return day

    def day_in_window(self, first: date, last: date, late: bool) -> date:
        """The first look comes soon after the invitation, the decision often in the last days before the deadline."""
        left = np.arange(max(0, (last - first).days), -1, -1)
        days = [last - timedelta(days=int(n)) for n in left]
        soon, deadline = np.exp(-left[::-1] / (0.3 * len(days))), np.exp(-left / 1.5)
        weight = 0.12 + deadline if late else soon + 0.3 * deadline
        return days[int(self.pick(range(len(days)), weight * [0.33 if is_day_off(d) else 1 for d in days]))]
