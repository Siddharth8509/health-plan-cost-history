"""A small vendor delivery for the tests: complete, and with nothing to complain about."""

from __future__ import annotations

import csv
import io

from src.sources.plan_feed.schema import BENEFIT_COLUMNS, FILES, MEDICAL_LIMITS

LIMITS = dict.fromkeys(MEDICAL_LIMITS.values(), "In-Network: $5,000 / Out-of-Network: Not Covered")


def text(name: str, rows: list[dict]) -> bytes:
    out = io.StringIO()
    writer = csv.DictWriter(out, FILES[name], restval="", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()


def plan(number: int, **changed: str) -> dict:
    benefits = dict.fromkeys(BENEFIT_COLUMNS, "In-Network: $30 / Out-of-Network: Not Covered")
    return {
        "id": f"P{number:02d}",
        "service_area_id": "S1",
        "level": "silver",
        **LIMITS,
        **benefits,
        **changed,
    }


def addresses(count: int) -> list[dict]:
    return [{"county_id": "04013", "zip_code_id": str(85001 + n)} for n in range(count)]


def delivery(count: int = 10, price: float = 400, places: int = 20, **changed: bytes) -> dict[str, bytes]:
    """`count` plans at one price, sold at `places` addresses."""
    plans = [plan(n) for n in range(count)]
    sold_at = addresses(places)
    files = {
        "plans": text("plans", plans),
        "pricings": text("pricings", [{"plan_id": p["id"], "rating_area_id": "AZ01", "age_40": price} for p in plans]),
        "issuers": text("issuers", [{"id": "1", "name": "Issuer"}]),
        "counties": text("counties", [{"id": "04013", "name": "Maricopa"}]),
        "rating_areas": text("rating_areas", [{"id": "AZ01"}]),
        "service_areas": text("service_areas", [{"id": "S1"}]),
        "plan_counties": text("plan_counties", [{"plan_id": p["id"], "county_id": "04013"} for p in plans]),
        "zip_counties": text("zip_counties", [{"rating_area_id": "AZ01", **a} for a in sold_at]),
        "service_area_zip_counties": text("service_area_zip_counties", [{"service_area_id": "S1", **a} for a in sold_at]),
    }  # fmt: skip
    return {**files, **changed}
