"""Every rule of SPEC.md worked out by hand, and the array code against a slow, obvious version of itself."""

from __future__ import annotations

from math import isnan, nan
from pathlib import Path

import numpy as np
import pytest

from src.pipelines.expected_oop.calculator import (
    HOUSEHOLDS,
    SIZES,
    Limits,
    Service,
    Shares,
    expected_cost,
    read_assumptions,
)

ONE_MODERATE = next(i for i, h in enumerate(HOUSEHOLDS) if tuple(h) == (0, 1, 0, 0))
TWO_MODERATE = next(i for i, h in enumerate(HOUSEHOLDS) if tuple(h) == (0, 2, 0, 0))


def service(uses: float, price: float, drug: bool = False) -> Service:
    return Service("s", drug, (uses, uses, uses, uses * 10), price)


def cost(
    services: list[Service],
    shares: list[dict],
    household: int = ONE_MODERATE,
    per_person: bool = False,
    **limits: float,
) -> float:
    """One plan. The family limits are twice the individual ones."""
    values = {
        "deductible": 1000,
        "out_of_pocket": 5000,
        "drug_deductible": nan,
        "drug_out_of_pocket": nan,
        **limits,
    }
    empty = {
        "covered": True,
        "copay_before": nan,
        "copay_after": 0,
        "coinsurance": 0,
        "first_visits": nan,
        "first_visits_copay": nan,
    }
    filled = [{**empty, **s} for s in shares]
    result, _ = expected_cost(
        Limits(
            **{k: np.array([[v, v * 2]], dtype=float) for k, v in values.items()},
            per_person=np.array([per_person]),
        ),
        Shares(
            **{k: np.array([[s[k] for s in filled]], dtype=bool if k == "covered" else float) for k in empty}
        ),
        services,
    )
    return round(float(result[0, household]), 2)


def test_there_are_209_households() -> None:
    assert len(HOUSEHOLDS) == 209
    assert SIZES.min() == 1
    assert SIZES.max() == 6


def test_before_the_deductible_the_member_pays_the_full_price() -> None:
    assert cost([service(3, 200)], [{"coinsurance": 0.2}]) == 600


def test_after_the_deductible_the_member_pays_a_share() -> None:
    # 1,000 deductible, then 20% of the other 1,000
    assert cost([service(1, 2000)], [{"coinsurance": 0.2}]) == 1200


def test_a_copay_from_day_one_does_not_count_towards_the_deductible() -> None:
    # 10 visits x $30, and the operation still meets the whole deductible: 1,000 + 10% of 1,000
    assert cost([service(10, 150), service(1, 2000)], [{"copay_before": 30}, {"coinsurance": 0.1}]) == 1400


def test_copay_and_coinsurance_add_up_after_the_deductible() -> None:
    # $1,000 deductible covers half a stay; the other half costs 0.5 x ($250 + 20% of $2,000)
    assert cost([service(1, 2000)], [{"copay_after": 250, "coinsurance": 0.2}]) == 1325


def test_nobody_pays_more_than_the_price() -> None:
    assert cost([service(2, 15)], [{"copay_before": 40}]) == 30


def test_the_yearly_maximum_stops_the_bills() -> None:
    assert cost([service(1, 90_000)], [{"coinsurance": 0.5}], out_of_pocket=5000) == 5000


def test_the_worked_example_in_the_specification() -> None:
    bills = [service(1, 160), service(1, 5000)]
    shares = [{"copay_before": 40}, {"coinsurance": 0.2}]
    assert cost(bills, shares) == 1840
    assert cost(bills, shares, out_of_pocket=1500) == 1500


def test_a_service_that_is_not_covered_has_no_maximum() -> None:
    assert cost([service(1, 90_000)], [{"covered": False}], out_of_pocket=5000) == 90_000


def test_the_first_visits_have_their_own_price() -> None:
    # 3 visits x $25, then 2 at the full price of $100
    assert cost([service(5, 100)], [{"first_visits": 3, "first_visits_copay": 25, "coinsurance": 0.3}]) == 275


def test_drugs_share_the_medical_deductible_when_they_have_none_of_their_own() -> None:
    bills = [service(1, 800), service(1, 800, drug=True)]
    assert cost(bills, [{}, {}]) == 1000


def test_drugs_with_their_own_deductible_and_maximum() -> None:
    bills = [service(1, 800), service(1, 800, drug=True)]
    assert cost(bills, [{}, {}], drug_deductible=250) == 1050
    # The drug maximum of 300 limits the drugs, not the medical bill (the reference mixed these up).
    assert cost(bills, [{}, {"coinsurance": 0.5}], drug_deductible=250, drug_out_of_pocket=300) == 1100


def test_a_family_uses_the_family_limits() -> None:
    assert cost([service(1, 5000)], [{}], household=TWO_MODERATE) == 2000


def test_the_order_of_bills_is_averaged() -> None:
    # Operation first: 1,000 + 0 for drugs. Drugs first: 500 + 500 on the operation + 20% of its other 1,500.
    bills = [service(1, 2000), service(1, 500)]
    assert cost(bills, [{"coinsurance": 0.2}, {}]) == pytest.approx((1000 + 200 + 0 + 500 + 500 + 300) / 2)


def one_plan(per_person: bool) -> tuple[Limits, Shares]:
    """Deductible 1,000 and maximum 5,000, twice that for a family. After the deductible 20%."""
    amounts = (np.array([[v, 2 * v]], dtype=float) for v in (1000, 5000, nan, nan))
    after = (np.array([[v]], dtype=float) for v in (nan, 0, 0.2, nan, nan))
    return Limits(*amounts, per_person=np.array([per_person])), Shares(np.array([[True]]), *after)


THREE_MODERATE = next(i for i, h in enumerate(HOUSEHOLDS) if tuple(h) == (0, 3, 0, 0))
ONE_WELL_ONE_ILL = next(i for i, h in enumerate(HOUSEHOLDS) if tuple(h) == (1, 0, 0, 1))


def test_with_limits_per_person_a_family_never_pays_more_than_its_members_would_alone() -> None:
    # Visits of $400: one for the healthy person, ten for the ill one.
    # Alone: 400, and 1,000 + 20% of 3,000 = 1,600. Together 2,000.
    # Under the family deductible: 2,000 + 20% of the other 2,400 = 2,480.
    bills, share = [service(1, 400)], [{"coinsurance": 0.2}]
    assert cost(bills, share, ONE_WELL_ONE_ILL) == 2480
    assert cost(bills, share, ONE_WELL_ONE_ILL, per_person=True) == 2000


def test_the_family_limits_still_count_when_they_are_lower() -> None:
    # Three operations of $5,000. Alone each pays 1,000 + 20% of 4,000 = 1,800, but never more than 1,400: 4,200 together.
    # The family never pays more than its own yearly maximum of 2,800.
    bills, share = [service(1, 5000)], [{"coinsurance": 0.2}]
    assert cost(bills, share, THREE_MODERATE, per_person=True, out_of_pocket=1400) == 2800


def test_a_bad_year_has_the_same_limits_per_person() -> None:
    # Visits of $300. Expected: 300 for the healthy person and 1,000 + 20% of 2,000 = 1,400 for the ill one.
    # In a bad year both pay 1,400. So the risk is 2,800 - 1,700.
    limits, shares = one_plan(per_person=True)
    total, risk = expected_cost(limits, shares, [service(1, 300)])
    assert total[0, ONE_WELL_ONE_ILL] == pytest.approx(1700)
    assert risk[0, ONE_WELL_ONE_ILL] == pytest.approx(1100)
    assert (risk >= -1e-9).all()


def test_risk_is_the_extra_cost_when_everybody_needs_the_most_care() -> None:
    limits, shares = one_plan(per_person=False)
    total, risk = expected_cost(limits, shares, [service(1, 100)])
    extensive = next(i for i, h in enumerate(HOUSEHOLDS) if tuple(h) == (0, 0, 0, 1))
    assert total[0, ONE_MODERATE] == 100
    assert risk[0, ONE_MODERATE] == 900
    assert risk[0, extensive] == 0
    assert (risk >= -1e-9).all()


# ---------------------------------------------------------------------- the same rules, slowly
def slow_cost(limits: dict, shares: list[dict], services: list[Service], household: tuple[int, ...]) -> float:
    size = sum(household)
    column = 0 if size == 1 else 1

    def walk(order: list[int]) -> float:
        left = {"medical": limits["deductible"][column], "drug": limits["drug_deductible"][column]}
        room = {"medical": limits["out_of_pocket"][column], "drug": limits["drug_out_of_pocket"][column]}
        total = 0.0
        for i in order:
            s, share = services[i], shares[i]
            uses = sum(n * u for n, u in zip(household, s.usage, strict=True))
            if not share["covered"]:
                total += uses * s.price
                continue
            account = "drug" if s.is_drug and not isnan(left["drug"]) else "medical"
            cap = "drug" if s.is_drug and not isnan(room["drug"]) else "medical"
            pay = 0.0
            if not isnan(share["first_visits"]):
                first = min(uses, share["first_visits"] * size)
                pay += first * min(share["first_visits_copay"], s.price)
                uses -= first
            if not isnan(share["copay_before"]):
                pay += uses * min(share["copay_before"], s.price)
            else:
                full = min(uses, left[account] / s.price)
                left[account] -= full * s.price
                pay += full * s.price
                pay += (uses - full) * min(share["copay_after"] + share["coinsurance"] * s.price, s.price)
            pay = min(pay, room[cap])
            room[cap] -= pay
            total += pay
        return total

    order = list(range(len(services)))
    together = (walk(order) + walk(order[::-1])) / 2
    if size == 1 or not limits["per_person"]:
        return together
    alone = sum(
        people * slow_cost(limits, shares, services, tuple(int(i == level) for i in range(4)))
        for level, people in enumerate(household)
        if people
    )
    return min(together, alone)


def test_all_households_agree_with_the_slow_version() -> None:
    rng = np.random.default_rng(7)
    services = read_assumptions()[2026]
    plans = 25
    base = rng.integers(0, 37, plans) * 250.0
    top = np.maximum(base, rng.integers(8, 42, plans) * 250.0)
    drug = np.where(rng.random(plans) < 0.3, rng.integers(1, 5, plans) * 250.0, nan)
    drug_top = np.where(np.isnan(drug) | (rng.random(plans) < 0.5), nan, 2000.0)
    both = lambda v: np.stack([v, v * 2], axis=1)  # noqa: E731
    limits = Limits(both(base), both(top), both(drug), both(drug_top), per_person=np.arange(plans) % 2 == 0)
    shape = (plans, len(services))
    visits = np.where(rng.random(shape) < 0.1, 3.0, nan)
    shares = Shares(
        covered=rng.random(shape) > 0.05,
        copay_before=np.where(rng.random(shape) < 0.4, rng.integers(0, 20, shape) * 5.0, nan),
        copay_after=np.where(rng.random(shape) < 0.3, rng.integers(0, 50, shape) * 10.0, 0),
        coinsurance=rng.integers(0, 6, shape) / 10,
        first_visits=visits,
        first_visits_copay=np.where(np.isnan(visits), nan, 25.0),
    )
    fast, _ = expected_cost(limits, shares, services)
    for p in range(plans):
        plan_limits = {
            k: getattr(limits, k)[p]
            for k in ("deductible", "out_of_pocket", "drug_deductible", "drug_out_of_pocket", "per_person")
        }
        plan_shares = [
            {k: getattr(shares, k)[p, i] for k in Shares.__dataclass_fields__} for i in range(len(services))
        ]
        for h in range(0, len(HOUSEHOLDS), 9):
            assert fast[p, h] == pytest.approx(
                slow_cost(plan_limits, plan_shares, services, tuple(HOUSEHOLDS[h]))
            )


def test_the_assumptions_file_is_complete() -> None:
    years = read_assumptions()
    assert set(years) == {2026, 2027}
    assert all(len(services) == 16 for services in years.values())


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("2026,1,a,other,1,1,1,1,5", "unknown benefit_type"),
        ("2026,1,a,medical,1,1,1,1,-5", "zero or more"),
        ("2026,1,a,medical,3,1,1,1,5", "fewer visits"),
        ("2026,1,a,medical,1,1,1,1,5\n2026,1,b,medical,1,1,1,1,5", "appears twice"),
    ],
)
def test_wrong_assumptions_are_refused(tmp_path: Path, line: str, message: str) -> None:
    file = tmp_path / "a.csv"
    file.write_text(
        "price_year,walk_order,benefit_name,benefit_type,essential,moderate,above_average,extensive,unit_price\n"
        + line
    )
    with pytest.raises(ValueError, match=message):
        read_assumptions(file)
