"""Vendor text -> silver tables, on a handful of plans that can be checked by reading."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest
from pyspark.sql import DataFrame, SparkSession

from src.sources.plan_feed import job_silver_plan_pricing as pricing
from src.sources.plan_feed import job_silver_plans as plans_job
from src.sources.plan_feed.current import newest_plans
from src.sources.plan_feed.delivery import can_be_read
from src.sources.plan_feed.job_silver_benefit_design import build_benefits
from src.sources.plan_feed.schema import BENEFIT_COLUMNS, CONVERTED, FILES

pytestmark = pytest.mark.spark
OCTOBER, JUNE, OPEN = datetime(2025, 10, 15), datetime(2026, 6, 1), datetime(9999, 12, 31)
PLAN = {
    "state": "AZ", "year": 2026, "id": "53901AZ0010001", "level": "expanded_bronze", "display_name": "Desert Bronze",
    "plan_type": "HMO", "service_area_id": "AZS001",
    "individual_medical_deductible": "In-Network: $7,500 / Out-of-Network: Not Covered",
    "family_medical_deductible": "In-Network: $15,000 / Out-of-Network: Not Covered",
    "individual_medical_moop": "In-Network: $9,200 / Out-of-Network: Not Covered",
    "family_medical_moop": "In-Network: $18,400 / Out-of-Network: Not Covered",
    "individual_drug_deductible": "In-Network: Included in Medical / Out-of-Network: Not Covered",
    "updated_at": "2025-09-30T06:00:00Z", "_valid_from": OCTOBER, "_valid_to": OPEN, "_is_active": True, "_batch_id": 1,
    "available_from": date(2025, 10, 15), "available_to": None,
}  # fmt: skip


def vendor(spark: SparkSession, *changes: dict) -> DataFrame:
    """Rows of the plans file: the plan above with some values changed, and everything else empty."""
    types = {"year": "int", "_valid_from": "timestamp", "_valid_to": "timestamp", "_is_active": "boolean", "_batch_id": "bigint",
             "available_from": "date", "available_to": "date"}  # fmt: skip
    names = [
        "state",
        "year",
        *FILES["plans"],
        "_valid_from",
        "_valid_to",
        "_is_active",
        "_batch_id",
        "available_from",
        "available_to",
    ]
    schema = ", ".join(f"`{n}` {types.get(n, 'string')}" for n in names)
    return spark.createDataFrame([tuple({**PLAN, **c}.get(n) for n in names) for c in changes], schema)


def test_plan_text_becomes_amounts_and_types(spark):
    row = plans_job.build_plans(vendor(spark, {"available_to": date(2026, 6, 1)})).first()
    assert (row.metal_level, row.plan_marketing_name, row.hios_issuer_id) == (
        "Expanded Bronze",
        "Desert Bronze",
        "53901",
    )
    assert row.medical_deductible_individual == 7500
    assert row.medical_maximum_out_of_pocket_family == 18400
    assert row.drug_deductible_individual is None, "drugs share the medical deductible"
    assert not row.drug_limits_assumed, "the vendor said so, we didn't guess"
    assert row.vendor_updated_at == datetime(2026, 6, 1), "withdrawing a plan is news about it too"


def test_a_plan_without_a_word_about_drugs_is_marked(spark):
    row = plans_job.build_plans(vendor(spark, {"individual_drug_deductible": None})).first()
    assert row.drug_limits_assumed


def test_plans_without_a_yearly_limit_are_refused(spark, monkeypatch):
    reported = []
    monkeypatch.setattr(plans_job, "record_rejected", lambda *args: reported.append(args[2:4]))
    found = plans_job.build_plans(
        vendor(spark, {}, {"id": "bad", "family_medical_moop": None}, {"id": "odd", "level": "tin"})
    )
    good, refused = plans_job.refuse(found)
    assert [r.plan_id for r in good.collect()] == ["53901AZ0010001"]
    assert refused == 2
    assert reported == [("no metal level or yearly limit", 2)]


def test_benefits_become_two_rows_each_inside_and_outside_the_network(spark):
    text = "In-Network: $40 / Out-of-Network: 50% after deductible"
    rows = build_benefits(vendor(spark, {"primary_care_physician": text})).collect()
    assert len(rows) == 2 * len(BENEFIT_COLUMNS)
    visit = {r.is_in_network: r for r in rows if r.benefit_name == "primary_care_physician"}
    assert (visit[True].copay_before_deduct, visit[True].share_type) == (40, "$")
    assert (visit[False].copay_before_deduct, visit[False].coinsurance) == (None, 50)
    empty = next(r for r in rows if r.benefit_name == "imaging" and r.is_in_network)
    assert empty.is_not_applicable, "no text means unknown, not free"


def test_the_newest_version_of_a_plan_counts_and_withdrawn_plans_stay(spark):
    corrected = {"_valid_from": JUNE, "display_name": "Desert Bronze Plus", "_batch_id": 2}
    vendor(
        spark,
        {"_valid_to": JUNE, "_is_active": False}, corrected,
        {"id": "gone", "_valid_to": JUNE, "_is_active": False},
        {"id": "other state", "state": "TX"},
    ).drop("available_from", "available_to").writeTo("lakehouse.bronze.cdc_plans").using("iceberg").createOrReplace()  # fmt: skip
    found = {r.id: r for r in newest_plans(spark, [("AZ", 2026)]).collect()}
    assert set(found) == {"53901AZ0010001", "gone"}
    plan = found["53901AZ0010001"]
    assert (plan.display_name, plan.available_from, plan.available_to) == (
        "Desert Bronze Plus",
        OCTOBER.date(),
        None,
    )
    assert found["gone"].available_to == JUNE.date()


# ---------------------------------------------------------------------- prices
def price_rows(spark: SparkSession, *rows: tuple) -> DataFrame:
    """Rows of (plan, rating area, price at every age, valid from, valid to)."""
    ages = [c for c in FILES["pricings"] if c.startswith("age_")]
    schema = "state string, year int, plan_id string, rating_area_id string, _valid_from timestamp, _valid_to timestamp, "
    schema += ", ".join(f"{c} string" for c in ages)
    return spark.createDataFrame(
        [
            ("AZ", 2026, plan, area, start, end, *[price] * len(ages))
            for plan, area, price, start, end in rows
        ],
        schema,
    )


def test_withdrawn_plans_keep_their_last_price(spark):
    plans = vendor(spark, {"id": "sold"}, {"id": "gone", "available_to": date(2026, 6, 1)})
    prices = price_rows(
        spark,
        ("sold", "AZ01", "300.00", OCTOBER, JUNE), ("sold", "AZ01", "310.00", JUNE, OPEN),
        ("gone", "AZ01", "250.00", OCTOBER, JUNE), ("never heard of", "AZ01", "1.00", OCTOBER, JUNE),
        ("no longer here", "AZ02", "1.00", OCTOBER, JUNE), ("unknown", "AZ01", "2.00", JUNE, OPEN),
    )  # fmt: skip
    found = {(r.plan_id, r.age_30) for r in pricing.usable_prices(prices, plans).collect()}
    assert found == {("sold", "310.00"), ("gone", "250.00"), ("unknown", "2.00")}


def places(spark: SparkSession, area: str, *rows: tuple) -> DataFrame:
    """Rows of (area, county, ZIP code, valid from, valid to). `area` names the kind of area."""
    schema = f"year int, {area} string, county_id string, zip_code_id string, _valid_from timestamp, _valid_to timestamp"
    return spark.createDataFrame([(2026, *r) for r in rows], schema)


def names_of(spark: SparkSession) -> DataFrame:
    return spark.createDataFrame([(2026, "04013", "Maricopa")], "year int, id string, name string")


def test_a_price_exists_only_where_the_plan_is_sold_and_per_county(spark):
    plans = vendor(spark, {"id": "p1"})
    prices = price_rows(spark, ("p1", "AZ01", "300.00", OCTOBER, OPEN), ("p1", "AZ02", "0", OCTOBER, OPEN))
    # ZIP code 85001 lies in two counties, 85999 in none where the plan is sold. 85002 is no longer in the area.
    always = (OCTOBER, OPEN)
    zips = places(
        spark, "rating_area_id",
        ("AZ01", "04013", "85001", *always), ("AZ01", "04021", "85001", *always), ("AZ01", "04013", "85999", *always),
        ("AZ02", "04019", "85701", *always), ("AZ01", "04013", "85002", OCTOBER, JUNE),
    )  # fmt: skip
    sold = places(
        spark, "service_area_id",
        ("AZS001", "04013", "85001", *always), ("AZS001", "04021", "85001", *always), ("AZS001", "04019", "85701", *always),
        ("OTHER", "04013", "85999", *always), ("AZS001", "04013", "85002", *always),
    )  # fmt: skip
    usable = pricing.usable_prices(prices, plans)
    rows = pricing.build_prices(plans, usable, zips, sold, names_of(spark)).where("age = 30").collect()
    assert {(r.zip_code, r.fips_code, r.county_name) for r in rows} == {
        ("85001", "04013", "Maricopa"),
        ("85001", "04021", None),
    }
    assert {(r.rating_area_id, r.base_premium) for r in rows} == {("AZ-01", Decimal("300.00"))}


def test_a_withdrawn_plan_keeps_its_prices_when_the_insurer_leaves_the_region(spark):
    # On 1 June the plan, its price and its whole service area disappear. The addresses move to another rating area.
    plans = vendor(
        spark, {"id": "gone", "available_to": JUNE.date()}, {"id": "stays", "service_area_id": "AZS002"}
    )
    prices = price_rows(
        spark, ("gone", "AZ01", "250.00", OCTOBER, JUNE), ("stays", "AZ01", "300.00", OCTOBER, JUNE),
        ("stays", "AZ03", "330.00", JUNE, OPEN),
    )  # fmt: skip
    zips = places(
        spark,
        "rating_area_id",
        ("AZ01", "04013", "85001", OCTOBER, JUNE),
        ("AZ03", "04013", "85001", JUNE, OPEN),
    )
    sold = places(
        spark,
        "service_area_id",
        ("AZS001", "04013", "85001", OCTOBER, JUNE),
        ("AZS002", "04013", "85001", OCTOBER, OPEN),
    )
    usable = pricing.usable_prices(prices, plans)
    rows = pricing.build_prices(plans, usable, zips, sold, names_of(spark)).where("age = 30").collect()
    assert sorted((r.plan_id, r.zip_code, r.rating_area_id, r.base_premium) for r in rows) == [
        ("gone", "85001", "AZ-01", Decimal("250.00")),
        ("stays", "85001", "AZ-03", Decimal("330.00")),
    ]


def test_what_the_check_of_a_delivery_lets_through_can_be_converted(spark):
    """The check reads values with Python, and silver with Spark. A value that only the check can read stops silver."""
    types = {"yes or no": "boolean", "a whole number": "int", "a number": "double", "an amount": "decimal(10,2)",
             "a date": "date", "a moment": "timestamp"}  # fmt: skip
    texts = ["true", "FALSE", "t", "Yes", "n", "1", "0", "007", "999999999", "2147483648", "-0.5", "1.", ".5", "1e3", "NaN", "$5",
             "99999999.99", "100000000", "1,200", "2027-01-01", "2027-02-29", "2027-1-1", "20270101", "2027-01-01T06:00:00Z",
             "2027-01-01 06:00:00.123456+05:30", "2027-01-01T25:00:00Z", "2027-01-01T06:00", "maybe", "99999999.999", "12.500",
             "12.505", "2027-01-01T06:00:00+99:99", "2027-01-01T06:00:00-19:00", "2027-01-01T06:00:00+14:00",
             "\u0661\u0662", "\u0662\u0660\u0662\u0667-\u0660\u0661-\u0660\u0661"]  # fmt: skip
    let_through = [(text, kind) for kind in types for text in texts if can_be_read(text, kind)]
    assert ("12.500", "an amount") in let_through
    assert ("12.505", "an amount") not in let_through, "silver would round a price, and nobody would know"
    assert (
        {kind for _, kind in let_through} == set(types) == {k for kinds in CONVERTED.values() for k in kinds}
    )
    converted = spark.createDataFrame(let_through, "text string, kind string").selectExpr(
        "text", "kind",
        "CASE kind " + " ".join(f"WHEN '{k}' THEN try_cast(text AS {t}) IS NOT NULL" for k, t in types.items()) + " END AS good",
    )  # fmt: skip
    assert [(row.text, row.kind) for row in converted.collect() if not row.good] == []


def test_silver_converts_no_column_that_the_check_does_not_know(spark):
    known = {column for columns in CONVERTED["plans"].values() for column in columns}
    odd = dict.fromkeys(set(FILES["plans"]) - known, "ask your broker")
    assert plans_job.build_plans(vendor(spark, odd)).first().plan_id == "ask your broker"
