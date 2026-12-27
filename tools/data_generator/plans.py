"""The vendor's feed: invented carriers and plans, with prices that match published averages.

What is real: the average prices per state and metal level (KFF), the federal age curve (HHS), the legal
limits on deductibles and out-of-pocket maximums (CMS). What is invented: carriers, plan names, plan designs.
"""

from __future__ import annotations

import copy
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np

from src.sources.plan_feed.schema import AGES, BENEFIT_COLUMNS, FILES
from tools.data_generator.geography import Geography, Place
from tools.data_generator.settings import CORRECTION_DATE, DELIVERY_DATES, PLAN_YEARS, Random, Settings

# Federal default age curve: price at each age compared with age 21.
_CURVE_15_TO_64 = (
    0.833, 0.859, 0.885, 0.913, 0.941, 0.970, 1.000, 1.000, 1.000, 1.000, 1.004, 1.024, 1.048, 1.087, 1.119,
    1.135, 1.159, 1.183, 1.198, 1.214, 1.222, 1.230, 1.238, 1.246, 1.262, 1.278, 1.302, 1.325, 1.357, 1.397,
    1.444, 1.500, 1.563, 1.635, 1.706, 1.786, 1.865, 1.952, 2.040, 2.135, 2.230, 2.333, 2.437, 2.548, 2.603,
    2.714, 2.810, 2.873, 2.952, 3.000,
)  # fmt: skip
AGE_CURVE = np.array([0.765] * 15 + list(_CURVE_15_TO_64) + [3.000])

# Average monthly price at age 40: cheapest bronze, cheapest silver, second-cheapest silver, cheapest gold.
KFF_TARGETS: dict[tuple[str, int], tuple[int, int, int, int]] = {
    ("AZ", 2026): (430, 519, 532, 602),
    ("AZ", 2027): (465, 604, 609, 748),
    ("GA", 2026): (485, 604, 615, 638),
    ("GA", 2027): (572, 722, 733, 785),
    ("OH", 2026): (400, 513, 513, 548),
    ("OH", 2027): (464, 596, 603, 646),
    ("TX", 2026): (426, 651, 661, 570),
    ("TX", 2027): (485, 723, 737, 643),
}
LEGAL_OUT_OF_POCKET_LIMIT = {2026: 10_600, 2027: 12_000}
# A plan that goes with a health savings account: lowest deductible and highest out-of-pocket maximum for one person.
# IRS Rev. Proc. 2025-19 (2026) and 2026-24 (2027). For a family both are doubled.
HSA_LIMITS = {2026: (1_700, 8_500), 2027: (1_750, 8_700)}
# From 2026 these always count as such a plan, whatever their limits (IRS Notice 2026-5).
ALWAYS_HSA = ("bronze", "expanded_bronze", "catastrophic")


@dataclass(frozen=True)
class Carrier:
    issuer_id: str  # five digits; real ones never start with 00
    name: str
    states: tuple[str, ...]
    network: str
    price: float
    networks: tuple[str, ...]
    statewide: bool = False

    @property
    def domain(self) -> str:
        return "".join(c for c in self.name.lower() if c.isalpha()) + ".example"

    @property
    def tobacco_factor(self) -> float:
        """How many times the normal price people pay who smoke. The law allows up to 1.5."""
        return 1.0 + (int(self.issuer_id) % 5) * 0.05


CARRIERS = (
    Carrier(
        "00101",
        "Copperline Health",
        ("AZ", "GA", "OH", "TX"),
        "Copperline Select",
        1.00,
        ("HMO", "EPO"),
        True,
    ),
    Carrier("00114", "Northfork Mutual", ("AZ", "OH", "TX"), "Northfork Open", 1.12, ("PPO", "EPO"), True),
    Carrier("00127", "Palisade Care", ("GA", "TX"), "Palisade Connect", 1.05, ("HMO", "POS"), True),
    Carrier("00133", "Juniper Health Plan", ("AZ", "GA"), "Juniper Local", 0.94, ("HMO",)),
    Carrier("00148", "Cedar Ridge Assurance", ("OH", "TX"), "Cedar Ridge Network", 1.03, ("EPO", "PPO")),
    Carrier("00152", "Lantern Health", ("AZ", "GA", "OH", "TX"), "Lantern Essential", 0.92, ("HMO", "EPO")),
    Carrier("00166", "Summitway Insurance", ("AZ", "OH"), "Summitway Preferred", 1.08, ("PPO", "POS")),
    Carrier("00179", "Riverbend Community Plan", ("GA", "OH"), "Riverbend Community", 0.96, ("HMO",)),
    Carrier("00185", "Harborstone Health", ("AZ", "GA", "TX"), "Harborstone Direct", 1.01, ("EPO", "HMO")),
    Carrier("00198", "Tallgrass Mutual", ("GA", "OH", "TX"), "Tallgrass Plus", 1.06, ("POS", "PPO")),
)
METAL_SHARE = {
    "silver": 0.35,
    "gold": 0.25,
    "expanded_bronze": 0.18,
    "bronze": 0.15,
    "platinum": 0.04,
    "catastrophic": 0.03,
}
METAL_LABEL = {
    "silver": "Silver", "gold": "Gold", "expanded_bronze": "Bronze", "bronze": "Bronze", "platinum": "Platinum",
    "catastrophic": "Catastrophic",
}  # fmt: skip
ACTUARIAL_VALUE = {
    "bronze": 0.60, "expanded_bronze": 0.645, "silver": 0.71, "gold": 0.80, "platinum": 0.90, "catastrophic": 0.57,
}  # fmt: skip


@dataclass
class Plan:
    plan_id: str
    year: int
    state: str
    carrier: Carrier
    metal: str
    network_type: str
    name: str
    service_area_id: str
    areas: frozenset[str]
    deductible: int
    out_of_pocket_max: int
    coinsurance: int
    is_hsa: bool
    style: str  # copay, coinsurance or hsa
    quality: float  # above 1 is a richer plan than others of its metal level, and costs more
    drug_deductible: int | None  # None: included in medical
    drug_out_of_pocket_max: int | None
    blank_drug_limits: bool
    market: str
    benefits: dict[str, str] = field(default_factory=dict)
    prices: dict[str, np.ndarray] = field(default_factory=dict)  # rating area -> monthly price per age
    withdrawn_on: date | None = None


@dataclass(frozen=True)
class Correction:
    state: str
    year: int
    plan_id: str
    change: str  # CORRECTED or WITHDRAWN
    column_name: str | None
    old_value: str | None
    new_value: str | None
    note: str


class PlanFeed:
    """All plans of every state and year, and how they change over time."""

    def __init__(self, settings: Settings, geography: Geography, rng: Random) -> None:
        self.settings = settings
        self.geography = geography
        self.rng = rng
        self.plans: dict[tuple[str, int], list[Plan]] = {}
        self.service_areas: dict[str, dict[str, tuple[Carrier, str, frozenset[str]]]] = {}
        self.corrections: list[Correction] = []
        for state in settings.states:
            self.service_areas[state] = self._service_areas(state)
            first = self._new_plans(state, 2026, settings.plans_per_state_year)
            self.plans[state, 2026] = first
            self.plans[state, 2027] = self._next_year(state, first)
        for key, plans in self.plans.items():
            for plan in plans:
                plan.benefits = self._benefit_texts(plan)
            self._set_prices(key, plans)
        self._make_corrections()

    # ------------------------------------------------------------------ where plans are sold
    def _service_areas(self, state: str) -> dict[str, tuple[Carrier, str, frozenset[str]]]:
        """Two carriers sell everywhere, so nobody is without a choice. The others pick regions."""
        areas = self.geography.areas(state)
        found: dict[str, tuple[Carrier, str, frozenset[str]]] = {}
        for carrier in (c for c in CARRIERS if state in c.states):
            number = f"{state}{carrier.issuer_id}"
            if carrier.statewide:
                found[f"{number}-S01"] = (carrier, "Statewide", frozenset(areas))
                continue
            shuffled = self.rng.sample(areas, len(areas))
            half = max(1, round(len(areas) * self.rng.uniform(0.22, 0.36)))
            rest = shuffled[half : half + max(1, round(len(areas) * 0.22))]
            found[f"{number}-S01"] = (carrier, "Region A", frozenset(shuffled[:half]))
            if rest:
                found[f"{number}-S02"] = (carrier, "Region B", frozenset(rest))
        return found

    # ------------------------------------------------------------------ plan designs
    def _new_plans(self, state: str, year: int, count: int, first_number: int = 1) -> list[Plan]:
        areas = list(self.service_areas[state].items())
        carriers = [c for c in CARRIERS if state in c.states]
        metals = self._metals(count, len(carriers))
        plans = []
        for i, metal in enumerate(metals):
            carrier = carriers[i % len(carriers)]
            options = [(key, a) for key, a in areas if a[0] is carrier]
            area_id, (_, _, sold_in) = options[(i // len(carriers)) % len(options)]
            plans.append(self._design(state, year, carrier, metal, area_id, sold_in, first_number + i))
        return plans

    def _metals(self, count: int, carriers: int) -> list[str]:
        """The first rounds guarantee that every statewide carrier has bronze, two silvers and gold."""
        start = [m for m in ("silver", "bronze", "gold", "silver") for _ in range(carriers)][:count]
        rest = [self.rng.pick(METAL_SHARE, METAL_SHARE.values()) for _ in range(count - len(start))]
        return start + rest

    def _design(
        self,
        state: str,
        year: int,
        carrier: Carrier,
        metal: str,
        area_id: str,
        areas: frozenset[str],
        number: int,
    ) -> Plan:
        rng, top = self.rng, LEGAL_OUT_OF_POCKET_LIMIT[year]
        style = rng.pick(("copay", "coinsurance", "hsa"), {
            "bronze": (0.10, 0.45, 0.45), "expanded_bronze": (0.60, 0.10, 0.30), "silver": (0.75, 0.15, 0.10),
            "gold": (0.80, 0.20, 0.0), "platinum": (0.9, 0.1, 0.0), "catastrophic": (0.0, 1.0, 0.0),
        }[metal])  # fmt: skip
        low, high = {
            "bronze": (0.72, 1.0), "expanded_bronze": (0.56, 0.80), "silver": (0.28, 0.62), "gold": (0.0, 0.19),
            "platinum": (0.0, 0.05), "catastrophic": (1.0, 1.0),
        }[metal]  # fmt: skip
        deductible = round(rng.uniform(low, high) * top / 250) * 250 if metal != "catastrophic" else top
        moop_low, moop_high = {
            "bronze": (0.9, 1.0), "expanded_bronze": (0.86, 1.0), "silver": (0.74, 0.96), "gold": (0.55, 0.85),
            "platinum": (0.22, 0.45), "catastrophic": (1.0, 1.0),
        }[metal]  # fmt: skip
        moop = min(top, max(deductible, round(rng.uniform(moop_low, moop_high) * top / 50) * 50))
        deductible = min(deductible, moop)
        coinsurance = rng.pick({
            "bronze": (40, 50), "expanded_bronze": (40, 50), "silver": (30, 35, 40), "gold": (20, 25, 30),
            "platinum": (10, 15), "catastrophic": (0,),
        }[metal])  # fmt: skip
        if style == "hsa":
            deductible, moop = hsa_design(metal, year, deductible, moop)
            coinsurance = rng.pick((0, 20, coinsurance))
        network_type = rng.pick(carrier.networks, (3, 2)[: len(carrier.networks)])
        separate_drugs = style == "copay" and metal != "catastrophic" and rng.chance(0.28)
        word = rng.pick(("Value", "Classic", "Secure", "Everyday", "Freedom", "Balance", "Core", "Complete"))
        ending = {"hsa": " HSA", "copay": rng.pick(("", " Copay", " First Dollar")), "coinsurance": ""}[style]
        return Plan(
            plan_id=f"{carrier.issuer_id}{state}{number // 10 + 1:03d}{number % 10 * 111 + 1:04d}",
            year=year,
            state=state,
            carrier=carrier,
            metal=metal,
            network_type=network_type,
            name=f"{carrier.name} {word} {METAL_LABEL[metal]} {deductible}{ending} {network_type}",
            service_area_id=area_id,
            areas=areas,
            deductible=deductible,
            out_of_pocket_max=moop,
            coinsurance=coinsurance,
            is_hsa=style == "hsa" or metal in ALWAYS_HSA,
            style=style,
            quality=float(np.exp(rng.np.normal(0, 0.05))) * (1.05 - 0.10 * deductible / top),
            drug_deductible=rng.pick((250, 500, 750, 1000)) if separate_drugs else None,
            drug_out_of_pocket_max=rng.pick((2000, 3500, 5000))
            if separate_drugs and rng.chance(0.25)
            else None,
            blank_drug_limits=rng.chance(0.03),
            market=rng.pick(("both", "on", "off"), (0.62, 0.23, 0.15)),
        )

    def _next_year(self, state: str, plans: list[Plan]) -> list[Plan]:
        """Most plans return with new limits, about one in eight disappears, and new ones take their place."""
        keep = []
        for number, old in enumerate(plans):
            # The first plans hold the guaranteed metal levels, so they always return.
            if number >= 24 and self.rng.chance(0.13):
                continue
            plan = copy.deepcopy(old)
            plan.year = 2027
            growth = self.rng.uniform(1.0, 1.13)
            top = LEGAL_OUT_OF_POCKET_LIMIT[2027]
            if plan.metal == "catastrophic":
                plan.deductible = plan.out_of_pocket_max = top
            else:
                plan.deductible = min(top, round(plan.deductible * growth / 250) * 250)
                plan.out_of_pocket_max = min(
                    top, max(plan.deductible, round(plan.out_of_pocket_max * growth / 50) * 50)
                )
            if plan.style == "hsa":
                plan.deductible, plan.out_of_pocket_max = hsa_design(
                    plan.metal, plan.year, plan.deductible, plan.out_of_pocket_max
                )
            plan.name = plan.name.replace(f" {old.deductible}", f" {plan.deductible}")
            keep.append(plan)
        fresh = self._new_plans(state, 2027, len(plans) - len(keep), first_number=len(plans) + 1)
        return keep + fresh

    # ------------------------------------------------------------------ the 40 benefits as free text
    def _benefit_texts(self, plan: Plan) -> dict[str, str]:
        rng, metal, coins = self.rng, plan.metal, plan.coinsurance
        after = f"{coins}% after deductible" if coins else "$0 after deductible"
        level = {"platinum": 0, "gold": 1, "silver": 2, "expanded_bronze": 3, "bronze": 3, "catastrophic": 3}[
            metal
        ]
        copays = plan.style == "copay"

        def copay(*by_level: int) -> str:
            return f"${by_level[level]}" if copays else after

        pcp = copay(10, 20, 40, 50)
        if metal == "catastrophic":
            pcp = "first 3 visit(s) $0 then $0 after deductible"
        elif plan.style == "coinsurance" and rng.chance(0.4):
            pcp = f"first {rng.pick((2, 3, 4))} visit(s) ${(15, 25, 40, 50)[level]} then {after}"
        hospital = (
            rng.pick((after, f"${(250, 400, 600, 800)[level]} plus {after}"), (0.85, 0.15))
            if coins
            else after
        )
        er = rng.pick((after, f"${(150, 300, 500, 750)[level]} plus {after}", f"${(200, 350, 600, 900)[level]} after deductible"),
                      (0.6, 0.2, 0.2)) if coins else after  # fmt: skip
        generic = copay(5, 10, 20, 25)
        brand = copay(25, 40, 70, 100) if level < 3 else after
        non_preferred = f"${(60, 80, 120, 150)[level]} after deductible" if copays else after
        specialty = f"{max(coins, 30)}% after deductible" if coins else after
        visit_limit = rng.pick((20, 30, 35, 60))
        inside = {
            "ambulance": after,
            "child_dental": rng.pick((after, "Not Covered"), (0.6, 0.4)),
            "child_eyewear": rng.pick(("$0", after)),
            "child_eye_exam": "$0",
            "durable_medical_equipment": after,
            "diagnostic_test": rng.pick((copay(10, 25, 50, 75), after), (0.4, 0.6)),
            "emergency_room": er,
            "generic_drugs": generic,
            "habilitation_services": copay(15, 30, 50, 60),
            "home_health_care": after,
            "hospice_service": after,
            "imaging": after,
            "inpatient_birth": hospital,
            "inpatient_facility": hospital,
            "inpatient_mental_health": hospital,
            "inpatient_physician": after,
            "inpatient_substance": hospital,
            "non_preferred_brand_drugs": non_preferred,
            "outpatient_facility": after,
            "outpatient_mental_health": pcp,
            "outpatient_physician": after,
            "outpatient_substance": pcp,
            "preferred_brand_drugs": brand,
            "prenatal_postnatal_care": rng.pick(("$0", after)),
            "preventative_care": "$0",
            "primary_care_physician": pcp,
            "rehabilitation_services": copay(15, 30, 50, 60),
            "skilled_nursing": after,
            "specialist": copay(25, 45, 80, 100),
            "specialty_drugs": specialty,
            "urgent_care": copay(20, 40, 60, 75),
            "imaging_center": after,
            "imaging_physician": after,
            "lab_test": rng.pick((copay(10, 20, 40, 50), after), (0.5, 0.5)),
            "nonpreferred_generic_drug_share": generic if not copays else copay(10, 20, 30, 40),
            "nonpreferred_specialty_drug_share": specialty,
            "outpatient_ambulatory_care_center": after,
            "prenatal_care": "$0",
            "postnatal_care": rng.pick(("$0", after)),
            "inpatient_birth_physician": after,
        }
        outside = (
            f"{min(80, coins + 20)}% after deductible"
            if plan.network_type in ("PPO", "POS")
            else "Not Covered"
        )
        texts = {}
        for name in BENEFIT_COLUMNS:
            same_everywhere = name in ("emergency_room", "ambulance")
            text = (
                f"In-Network: {inside[name]} / Out-of-Network: {inside[name] if same_everywhere else outside}"
            )
            if name in (
                "rehabilitation_services",
                "habilitation_services",
                "home_health_care",
                "skilled_nursing",
            ):
                text += f" | limit: {visit_limit} visit(s) per Benefit Period"
            texts[name] = text
        return texts

    # ------------------------------------------------------------------ prices
    def _set_prices(self, key: tuple[str, int], plans: list[Plan]) -> None:
        """Scale each rating area so that the state's averages equal the published ones."""
        state, _ = key
        bronze, silver, second_silver, gold = KFF_TARGETS[key]
        weight: dict[str, float] = defaultdict(float)
        for place in self.geography.by_state[state]:
            weight[place.rating_area] += place.weight
        areas = sorted(weight)
        share = np.array([weight[a] for a in areas]) / sum(weight.values())
        # The same region is expensive in both years: its factor depends on its name, not on the year.
        local = Random(self.settings.seed + sum(map(ord, state)))
        factor = np.exp(local.np.normal(0, 0.10, len(areas)))
        factor /= (factor * share).sum()
        for area, area_factor in zip(areas, factor, strict=True):
            carrier_here = {c.issuer_id: float(np.exp(self.rng.np.normal(0, 0.05))) for c in CARRIERS}
            groups: dict[str, list[tuple[float, Plan]]] = defaultdict(list)
            for plan in plans:
                if area in plan.areas:
                    raw = plan.quality * plan.carrier.price * carrier_here[plan.carrier.issuer_id]
                    groups["bronze" if "bronze" in plan.metal else plan.metal].append((raw, plan))
            for metal, members in groups.items():
                members.sort(key=lambda m: m[0])
                lowest = members[0][0]
                if metal == "silver":
                    second = members[1][0]
                    at_40 = [silver] + [second_silver * raw / second for raw, _ in members[1:]]
                else:
                    start = {
                        "bronze": bronze,
                        "gold": gold,
                        "platinum": gold * 1.24,
                        "catastrophic": bronze * 0.82,
                    }[metal]
                    at_40 = [start * raw / lowest for raw, _ in members]
                for price, (_, plan) in zip(at_40, members, strict=True):
                    plan.prices[area] = np.round(price * area_factor / AGE_CURVE[40] * AGE_CURVE, 2)

    # ------------------------------------------------------------------ what the vendor got wrong in 2026
    def _make_corrections(self) -> None:
        plans = [p for (_, year), group in self.plans.items() if year == 2026 for p in group]
        # Not the HSA designs: 500 less would put their deductible below the legal minimum.
        candidates = [
            p
            for p in plans
            if p.metal in ("silver", "expanded_bronze", "gold") and p.style != "hsa" and p.deductible >= 500
        ]
        withdrawable = [p for i, p in enumerate(plans) if i % self.settings.plans_per_state_year >= 24]
        chosen = self.rng.sample(candidates, max(2, len(plans) * 18 // 600))
        for plan in chosen:
            # The first delivery showed the deductible 500 lower than it is.
            wrong, right = max(0, plan.deductible - 500), plan.deductible
            plan.deductible = wrong
            for column, factor in (("individual_medical_deductible", 1), ("family_medical_deductible", 2)):
                self.corrections.append(
                    Correction(
                        plan.state, 2026, plan.plan_id, "CORRECTED", column,
                        limit_text(plan, wrong * factor), limit_text(plan, right * factor),
                        "Deductible was entered from last year's document",
                    )
                )  # fmt: skip
        for plan in self.rng.sample(
            [p for p in withdrawable if p not in chosen], max(1, len(plans) * 4 // 600)
        ):
            plan.withdrawn_on = CORRECTION_DATE
            self.corrections.append(
                Correction(
                    plan.state,
                    2026,
                    plan.plan_id,
                    "WITHDRAWN",
                    None,
                    None,
                    None,
                    "Carrier stopped selling this plan",
                )
            )

    # ------------------------------------------------------------------ the nine files
    def files(self, state: str, year: int) -> dict[str, list[dict[str, Any]]]:
        """The first delivery for one state and year, as rows per file."""
        places, plans = self.geography.by_state[state], self.plans[state, year]
        delivered = DELIVERY_DATES[year]
        counties: dict[str, list[Place]] = defaultdict(list)
        for place in places:
            counties[place.fips_code].append(place)
        service_areas = self.service_areas[state]
        rows: dict[str, list[dict[str, Any]]] = {
            "plans": [plan_row(p, delivered) for p in plans],
            "pricings": self._pricing_rows(state, plans, delivered),
            "issuers": [
                {"id": c.issuer_id, "name": c.name, "alternate_name": c.name.split()[0],
                 "logo_path": f"https://static.{c.domain}/logo.png"}
                for c in CARRIERS if state in c.states
            ],
            "counties": [
                {"id": fips, "name": group[0].county_name, "state_id": state, "rating_area_count": 1,
                 "service_area_count": sum(group[0].rating_area in a[2] for a in service_areas.values())}
                for fips, group in sorted(counties.items())
            ],
            "rating_areas": [{"id": a.replace("-", ""), "state_id": state} for a in self.geography.areas(state)],
            "service_areas": [
                {"id": key, "issuer_id": c.issuer_id, "name": f"{c.name} {name}"} for key, (c, name, _) in service_areas.items()
            ],
            "plan_counties": [
                {"plan_id": p.plan_id, "county_id": fips}
                for p in plans for fips, group in sorted(counties.items()) if group[0].rating_area in p.areas
            ],
            "zip_counties": [
                {"id": f"{p.zip_code}-{p.fips_code}", "rating_area_id": p.rating_area.replace("-", ""),
                 "county_id": p.fips_code, "zip_code_id": p.zip_code}
                for p in places
            ],
            "service_area_zip_counties": [
                {"county_id": p.fips_code, "service_area_id": key, "zip_code_id": p.zip_code}
                for key, (_, _, sold_in) in service_areas.items() for p in places if p.rating_area in sold_in
            ],
        }  # fmt: skip
        assert set(rows) == set(FILES)
        return rows

    def _pricing_rows(self, state: str, plans: list[Plan], delivered: date) -> list[dict[str, Any]]:
        year = plans[0].year
        rows = []
        for plan in plans:
            for area, prices in sorted(plan.prices.items()):
                dearer = tobacco_prices(prices, plan.carrier)
                row: dict[str, Any] = {
                    "plan_id": plan.plan_id, "rating_area_id": area.replace("-", ""), "single": prices[21],
                    "effective_date": f"{year}-01-01", "expiration_date": f"{year}-12-31", "source": "carrier",
                    "updated_at": f"{delivered}T06:00:00Z", "child_only": prices[0], "fixed_price": "false",
                }  # fmt: skip
                for age in AGES:
                    row[f"age_{age}"] = float(prices[age])
                    row[f"age_{age}_tobacco"] = float(dearer[age])
                rows.append(row)
        # A mistake real feeds have: prices for plans that are not in the plans file.
        for row in self.rng.sample(rows, max(1, len(rows) // 400)):
            rows.append({**row, "plan_id": f"{row['plan_id'][:7]}9990001"})
        return rows


def hsa_design(metal: str, year: int, deductible: int, maximum: int) -> tuple[int, int]:
    """Limits of a plan that is sold as an HSA plan. Bronze counts as one anyway, silver only within the legal limits."""
    lowest_deductible, highest_maximum = HSA_LIMITS[year]
    if metal not in ALWAYS_HSA:
        maximum = min(maximum, highest_maximum)
    return min(max(deductible, lowest_deductible), maximum), maximum


def tobacco_prices(prices: np.ndarray, carrier: Carrier) -> np.ndarray:
    """What people who smoke pay, by age. The law allows a higher price from 21 on."""
    dearer = prices.copy()
    dearer[..., 21:] = np.round(prices[..., 21:] * carrier.tobacco_factor, 2)
    return dearer


def limit_text(plan: Plan, amount: int) -> str:
    outside = f"${amount * 2:,}" if plan.network_type in ("PPO", "POS") else "Not Covered"
    return f"In-Network: ${amount:,} / Out-of-Network: {outside}"


def plan_row(plan: Plan, delivered: date) -> dict[str, Any]:
    """One line of the plans file. Columns that this vendor leaves empty are left out here too."""
    shared = "In-Network: Included in Medical / Out-of-Network: Included in Medical"

    def drug(amount: int | None, factor: int) -> str | None:
        if plan.blank_drug_limits:
            return None
        return shared if amount is None else limit_text(plan, amount * factor)

    c, url = plan.carrier, f"https://www.{plan.carrier.domain}"
    out_of_network = plan.network_type in ("PPO", "POS")
    stars = 3 + int(c.issuer_id) % 3
    row: dict[str, Any] = {
        **plan.benefits,
        "id": plan.plan_id, "carrier_name": c.name, "display_name": plan.name, "name": plan.name,
        "effective_date": f"{plan.year}-01-01", "expiration_date": f"{plan.year}-12-31",
        "plan_type": plan.network_type, "service_area_id": plan.service_area_id, "source": "carrier", "type": "ACAPlan",
        "adult_dental": "false", "age29_rider": "false", "dp_rider": "false", "fp_rider": "false",
        "benefits_summary_url": f"{url}/sbc/{plan.year}/{plan.plan_id}.pdf", "buy_link": f"{url}/buy/{plan.plan_id}",
        "customer_service_phone_number": f"800-555-01{int(c.issuer_id) % 100:02d}",
        "drug_formulary_url": f"{url}/formulary/{plan.year}",
        "family_drug_deductible": drug(plan.drug_deductible, 2), "family_drug_moop": drug(plan.drug_out_of_pocket_max, 2),
        "family_medical_deductible": limit_text(plan, plan.deductible * 2),
        "family_medical_moop": limit_text(plan, plan.out_of_pocket_max * 2),
        "individual_drug_deductible": drug(plan.drug_deductible, 1),
        "individual_drug_moop": drug(plan.drug_out_of_pocket_max, 1),
        "individual_medical_deductible": limit_text(plan, plan.deductible),
        "individual_medical_moop": limit_text(plan, plan.out_of_pocket_max),
        "hios_issuer_id": c.issuer_id, "hsa_eligible": str(plan.is_hsa).lower(), "level": plan.metal,
        "logo_url": f"https://static.{c.domain}/logo.png",
        "on_market": str(plan.market in ("on", "both")).lower(), "off_market": str(plan.market in ("off", "both")).lower(),
        "out_of_network_coverage": str(out_of_network).lower(),
        "plan_market": {"both": "both_markets", "on": "on_market", "off": "off_market"}[plan.market],
        "actuarial_value": ACTUARIAL_VALUE[plan.metal], "estimated_actuarial_value": ACTUARIAL_VALUE[plan.metal],
        "chiropractic_services": plan.benefits["rehabilitation_services"], "coinsurance": plan.coinsurance,
        "plan_coinsurance": plan.coinsurance, "embedded_deductible": "embedded" if plan.style != "hsa" else "non_embedded",
        "gated": str(plan.network_type in ("HMO", "POS")).lower(), "mail_order_rx": 2.5, "plan_calendar": "calendar_year",
        "skilled_nursing_facility_365": "false", "essential_health_benefits_percentage": 100, "covered_ages": "all_ages",
        "formulary_name": f"{c.name} {plan.year} Formulary", "issuer_plan_code": plan.plan_id[7:],
        "key_benefits_complete": "true", "sbc_name": plan.name, "updated_at": f"{delivered}T06:00:00Z",
        "actively_marketed": "true", "network_size": 2000 + int(c.issuer_id) * 37 % 9000, "network_name": c.network,
        "infertility_treatment_rider": "false", "abortion_rider": "false", "telemedicine": "true",
        "carrier_disclaimers": "Rates are subject to approval by the state.",
        "summary_of_benefits_url": f"{url}/sbc/{plan.year}/{plan.plan_id}.pdf",
        "network_provider_directory_url": f"{url}/doctors", "carrier_brand_id": int(c.issuer_id),
        "cms_quality_ratings_overall": stars, "cms_quality_ratings_medical_care": min(5, stars + 1),
        "cms_quality_ratings_member_experience": stars, "cms_quality_ratings_plan_administration": max(1, stars - 1),
        "standardized_plan": "false",
    }  # fmt: skip
    return row


__all__ = ["AGE_CURVE", "KFF_TARGETS", "PLAN_YEARS", "Plan", "PlanFeed", "plan_row"]
