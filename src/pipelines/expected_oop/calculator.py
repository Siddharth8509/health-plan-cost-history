"""What a household can expect to pay itself in a year, for every plan. See SPEC.md for the rules.

All plans and all 209 kinds of household are calculated together as arrays of shape (plans, households), which
takes a fraction of a second. There is no Spark in here, so every rule can be tested with pencil and paper.
"""

from __future__ import annotations

import csv
import itertools
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

CARE_LEVELS = ("essential", "moderate", "above_average", "extensive")
MAX_HOUSEHOLD = 6
ASSUMPTIONS_FILE = Path(__file__).with_name("assumptions.csv")
Array = np.ndarray

# How many people need each care level, for households of one to six people: 209 combinations.
HOUSEHOLDS: Array = np.array(
    [
        c
        for c in itertools.product(range(MAX_HOUSEHOLD + 1), repeat=len(CARE_LEVELS))
        if 1 <= sum(c) <= MAX_HOUSEHOLD
    ]
)
SIZES: Array = HOUSEHOLDS.sum(axis=1)
# Where the four households of a single person are, one per care level.
ALONE: Array = np.array(
    [np.flatnonzero((one == HOUSEHOLDS).all(axis=1))[0] for one in np.eye(len(CARE_LEVELS))]
)


@dataclass(frozen=True)
class Service:
    name: str
    is_drug: bool
    usage: tuple[float, ...]  # times per person and year, by care level
    price: float


@dataclass(frozen=True)
class Limits:
    """Yearly limits per plan. The amounts have shape (plans, 2): one person, and a family.

    An empty drug limit (NaN) means that drugs count towards the medical one. `per_person` has shape (plans,) and
    says that everybody in a family also has the limits of a single person. Insurers call that "embedded".
    """

    deductible: Array
    out_of_pocket: Array
    drug_deductible: Array
    drug_out_of_pocket: Array
    per_person: Array  # bool


@dataclass(frozen=True)
class Shares:
    """What the member pays per service. Each array has shape (plans, services); NaN means empty."""

    covered: Array  # bool
    copay_before: Array
    copay_after: Array
    coinsurance: Array  # 0 to 1
    first_visits: Array
    first_visits_copay: Array


def read_assumptions(path: Path = ASSUMPTIONS_FILE) -> dict[int, list[Service]]:
    """The services per plan year, in walking order. Stops at anything that can't be right."""
    years: dict[int, list[tuple[int, Service]]] = {}
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            usage = tuple(float(row[level]) for level in CARE_LEVELS)
            service = Service(
                row["benefit_name"], row["benefit_type"] == "drug", usage, float(row["unit_price"])
            )
            if row["benefit_type"] not in ("medical", "drug"):
                raise ValueError(f"{service.name}: unknown benefit_type {row['benefit_type']!r}")
            if not all(np.isfinite([*usage, service.price])) or min(*usage, service.price) < 0:
                raise ValueError(f"{service.name}: usage and price must be numbers of zero or more")
            if list(usage) != sorted(usage):
                raise ValueError(f"{service.name}: more care can't mean fewer visits")
            years.setdefault(int(row["price_year"]), []).append((int(row["walk_order"]), service))
    result = {}
    for year, services in years.items():
        services.sort(key=lambda s: s[0])
        names = [s.name for _, s in services]
        if len(set(names)) != len(names) or len({n for n, _ in services}) != len(names):
            raise ValueError(f"{year}: a service or a walk_order appears twice")
        result[year] = [s for _, s in services]
    return result


def expected_cost(limits: Limits, shares: Shares, services: Sequence[Service]) -> tuple[Array, Array]:
    """Expected yearly cost and risk, both of shape (plans, households).

    The order in which bills arrive decides which of them fall under the deductible, and nobody knows it. So
    the year is walked twice, forwards and backwards, and the average counts.
    """
    forwards = range(len(services))
    cost = (
        _walk(limits, shares, services, forwards) + _walk(limits, shares, services, reversed(forwards))
    ) / 2
    # With limits per person, a family never pays more than its members would pay alone.
    everybody_alone = cost[:, ALONE] @ HOUSEHOLDS.T
    cost = np.where(limits.per_person[:, None], np.minimum(cost, everybody_alone), cost)
    # Risk: how much more it would be if everybody needed the most care.
    worst = {int(size): i for i, (size, h) in enumerate(zip(SIZES, HOUSEHOLDS, strict=True)) if h[-1] == size}
    all_extensive = cost[:, [worst[int(s)] for s in SIZES]]
    return cost, all_extensive - cost


def _walk(limits: Limits, shares: Shares, services: Sequence[Service], order: Iterable[int]) -> Array:
    """One pass over the year. Returns what the household pays in total."""
    column = np.where(SIZES == 1, 0, 1)  # one person uses the individual limits, two or more the family ones
    plans = len(limits.deductible)
    own_deductible = ~np.isnan(limits.drug_deductible)[:, column]
    own_maximum = ~np.isnan(limits.drug_out_of_pocket)[:, column]
    # Index 0 is the medical account, index 1 the separate drug account (unused where drugs share the medical one).
    deductible = np.stack([limits.deductible[:, column], np.nan_to_num(limits.drug_deductible)[:, column]])
    maximum = np.stack([limits.out_of_pocket[:, column], np.nan_to_num(limits.drug_out_of_pocket)[:, column]])
    total = np.zeros((plans, len(HOUSEHOLDS)))

    for i in order:
        service = services[i]
        price = service.price
        uses = np.broadcast_to(HOUSEHOLDS @ np.array(service.usage), total.shape)
        covered = shares.covered[:, i, None]

        # A few visits may have a price of their own. They don't touch the deductible.
        first = np.minimum(uses, np.nan_to_num(shares.first_visits[:, i, None]) * SIZES)
        pay = first * np.minimum(np.nan_to_num(shares.first_visits_copay[:, i, None]), price)
        rest = uses - first

        # Which deductible is used up by this service?
        use_drug_deductible = service.is_drug & own_deductible
        left = np.where(use_drug_deductible, deductible[1], deductible[0])
        day_one = ~np.isnan(shares.copay_before[:, i, None])
        at_full_price = np.where(day_one | ~covered, 0, np.minimum(rest, left / price if price else rest))
        towards_deductible = at_full_price * price
        share = np.nan_to_num(shares.copay_after[:, i, None]) + shares.coinsurance[:, i, None] * price
        per_use = np.minimum(np.where(day_one, np.nan_to_num(shares.copay_before[:, i, None]), share), price)
        pay = pay + towards_deductible + (rest - at_full_price) * per_use
        deductible[0] -= np.where(use_drug_deductible, 0, towards_deductible)
        deductible[1] -= np.where(use_drug_deductible, towards_deductible, 0)

        # Nobody pays more than the yearly maximum for services that the plan covers.
        use_drug_maximum = service.is_drug & own_maximum
        room = np.where(use_drug_maximum, maximum[1], maximum[0])
        pay = np.minimum(pay, room)
        pay = np.where(covered, pay, 0)
        maximum[0] -= np.where(use_drug_maximum, 0, pay)
        maximum[1] -= np.where(use_drug_maximum, pay, 0)
        total = total + np.where(covered, pay, uses * price)
    return total
