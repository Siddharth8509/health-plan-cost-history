"""The ranking rules of SPEC.md on a tiny market that can be checked by eye."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest
from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F

from src.pipelines.recommendations import job_gold_plan_recommendations as job
from src.pipelines.recommendations.job_gold_plan_recommendations import removed, split_work
from src.pipelines.recommendations.job_publish_recommendations import refusals
from src.pipelines.recommendations.ranking import (
    MEASURES,
    enrollments,
    household_members,
    households,
    offers,
    paying_ages,
    rank_offers,
    read_weights,
    unreadable_dates,
)
from src.sources.plan_feed import delivery

spark_test = pytest.mark.spark


def test_weights_are_read_and_checked(tmp_path: Path) -> None:
    weights = read_weights()
    assert set(weights) == {"LOW", "MEDIUM", "HIGH"}
    assert weights["LOW"]["bad_year"] > weights["HIGH"]["bad_year"]
    wrong = tmp_path / "w.csv"
    wrong.write_text("risk_tolerance,premium,yearly_cost,bad_year,coverage\nLOW,0.5,0.4,0.3,0.2\n")
    with pytest.raises(ValueError, match="add up to 1"):
        read_weights(wrong)


@pytest.mark.parametrize(
    ("online", "new", "problems"),
    [
        ({}, {2026: 10}, 0),
        ({2026: 100}, {2026: 71}, 0),
        ({2026: 100}, {2026: 69}, 1),
        ({2026: 100, 2027: 50}, {2026: 100}, 1),
        ({2026: 100}, {}, 2),
    ],
)
def test_publishing_refuses_a_shrunken_result(online: dict, new: dict, problems: int) -> None:
    assert len(refusals(online, new)) == problems


# ---------------------------------------------------------------------- enrollments
PERIODS = (
    "id string, type string, employee_id string, employer_id string, onboarding_until string, effective_from string, "
    "allowance int, waived_at timestamp"
)


def known_enrollments(spark: SparkSession, *rows: tuple, as_of: str = "2026-06-01 12:00:00") -> DataFrame:
    periods = spark.createDataFrame(list(rows), PERIODS)
    benefits = spark.createDataFrame(
        [
            ("p2", "MAJOR_MEDICAL", datetime(2026, 5, 10)),
            ("p2", "MAJOR_MEDICAL", datetime(2026, 5, 20)),
            ("p1", "DENTAL", datetime(2026, 5, 1)),
        ],
        "period_id string, benefit_type string, submitted_at timestamp",
    )
    preferences = spark.createDataFrame(
        [("p2", "FINANCIAL_RISK_TOLERANCE", "LOW")], "onboarding_period_id string, type string, value string"
    )
    return enrollments(periods, benefits, preferences, F.lit(as_of).cast("timestamp"))


def enrolled(spark: SparkSession, *rows: tuple, **options: str) -> dict[str, dict]:
    found = known_enrollments(spark, *rows, **options)
    return {r["onboarding_period_id"]: r.asDict() for r in found.collect()}


@spark_test
def test_a_list_freezes_at_submit_waive_or_close(spark: SparkSession) -> None:
    found = enrolled(
        spark,
        (
            "p1",
            "SHOPPING",
            "e1",
            "r1",
            "2026-06-20",
            "2026-07-01",
            None,
            None,
        ),  # still open; a dental choice is no decision
        ("p2", "SHOPPING", "e2", "r1", "2026-06-20", "2026-07-01", 400, None),  # submitted 10 May
        ("p3", "SHOPPING", "e3", "r1", "2026-06-20", "2026-07-01", 400, datetime(2026, 5, 15)),  # waived
        ("p4", "SHOPPING", "e4", "r1", "2026-05-31", "2026-07-01", 400, None),  # window closed yesterday
        ("p5", "REPORTING", "e5", "r1", "2026-06-20", "2026-07-01", 400, None),  # brings own insurance
    )
    # The moments above are UTC. Midnight in UTC is still the evening before where the employers are.
    assert {k: (v["is_frozen"], v["choice_date"]) for k, v in found.items()} == {
        "p1": (False, date(2026, 6, 1)),
        "p2": (True, date(2026, 5, 9)),
        "p3": (True, date(2026, 5, 14)),
        "p4": (True, date(2026, 5, 31)),  # the last day on which something could be chosen
    }
    assert (found["p1"]["allowance"], found["p1"]["risk_tolerance"]) == (0, "MEDIUM")
    assert found["p2"]["risk_tolerance"] == "LOW"
    assert found["p1"]["plan_year"] == 2026


@spark_test
@pytest.mark.parametrize(
    ("until", "moment", "frozen"),
    [
        ("2026-12-15", "2026-12-16 05:59:00", False),  # 23:59 on 15 December in Chicago, six hours behind UTC
        ("2026-12-15", "2026-12-16 06:00:00", True),
        ("2026-06-30", "2026-07-01 04:59:00", False),  # in summer the difference is five hours
        ("2026-06-30", "2026-07-01 05:00:00", True),
    ],
)
def test_a_window_closes_at_midnight_where_the_employers_are(
    spark: SparkSession, until: str, moment: str, frozen: bool
) -> None:
    period = ("p1", "SHOPPING", "e1", "r1", until, "2027-01-01", 400, None)
    found = enrolled(spark, period, as_of=moment)["p1"]
    assert (found["is_frozen"], str(found["choice_date"])) == (frozen, until)


@spark_test
def test_a_choice_in_the_evening_belongs_to_that_day(spark: SparkSession) -> None:
    # Waived on 14 May at 21:00 in Chicago, which is 15 May at 02:00 in UTC.
    period = ("p1", "SHOPPING", "e1", "r1", "2026-06-20", "2026-07-01", 400, datetime(2026, 5, 15, 2))
    assert enrolled(spark, period)["p1"]["choice_date"] == date(2026, 5, 14)


@spark_test
def test_a_start_that_has_passed_moves_until_somebody_decides(spark: SparkSession) -> None:
    """Coverage starts on the first of a month after the choice. The application moves the start when somebody decides,
    so until then the list has to be ahead of it. Today is 14 October."""

    def period(name: str, start: str, until: str = "2026-10-30", waived: datetime | None = None) -> tuple:
        return (name, "SHOPPING", "e1", "r1", until, start, 400, waived)

    found = enrolled(
        spark,
        period("passed", "2026-10-01"),
        period("long_passed", "2026-08-01"),
        period("next_month", "2026-11-01"),
        period("later", "2026-12-01"),
        period("next_year", "2027-01-01"),
        period("decided", "2026-10-01", waived=datetime(2026, 10, 5)),
        period("closed", "2026-10-01", until="2026-10-13"),
        as_of="2026-10-14 17:00:00",
    )
    assert {k: str(v["effective_from"]) for k, v in found.items()} == {
        "passed": "2026-11-01",
        "long_passed": "2026-11-01",
        "next_month": "2026-11-01",
        "later": "2026-12-01",
        "next_year": "2027-01-01",
        "decided": "2026-10-01",  # the application has moved this one, if it had to
        "closed": "2026-10-01",
    }
    assert {v["plan_year"] for k, v in found.items() if k != "next_year"} == {2026}
    assert found["next_year"]["plan_year"] == 2027


@spark_test
@pytest.mark.parametrize(
    ("moment", "start"),
    [
        ("2026-11-01 04:59:00", "2026-11-01"),  # 23:59 on 31 October in Chicago
        # Whoever chooses on the first of a month waits for the next one.
        ("2026-11-01 05:00:00", "2026-12-01"),
        ("2026-11-30 18:00:00", "2026-12-01"),
        # From now on it is too late for a plan of this year, so the list stays as it was yesterday.
        ("2026-12-01 18:00:00", "2026-12-01"),
    ],
)
def test_the_new_start_is_the_first_of_the_next_month(spark: SparkSession, moment: str, start: str) -> None:
    period = ("p1", "SHOPPING", "e1", "r1", "2026-12-20", "2026-10-01", 400, None)
    found = enrolled(spark, period, as_of=moment)["p1"]
    assert (str(found["effective_from"]), found["plan_year"]) == (start, 2026)


@spark_test
def test_who_has_a_birthday_before_the_new_start_pays_for_the_new_age(spark: SparkSession) -> None:
    period = ("p1", "SHOPPING", "e1", "r1", "2026-10-30", "2026-10-01", 400, None)
    worker = ("p1", "i1", "EMPLOYEE", "AZ", "85001", "04013", "1975-10-26", None, False)
    (member,) = household_members(
        spark.createDataFrame([worker], MEMBER),
        known_enrollments(spark, period, as_of="2026-10-14 17:00:00"),
    ).collect()
    assert member["age"] == 51  # 50 on the planned start of 1 October


@spark_test
def test_a_date_that_nobody_can_read_stops_only_that_enrollment(spark: SparkSession) -> None:
    """These dates are text in the HR database. One of them in another form would otherwise stop the lists of everybody."""

    def period(
        name: str, until: str = "2026-06-20", start: str = "2026-07-01", waived: datetime | None = None
    ) -> tuple:
        return (name, "SHOPPING", "e1", "r1", until, start, 400, waived)

    def person(name: str, born: str | None, number: int = 0) -> tuple:
        return (name, f"{name}{number}", "EMPLOYEE", "AZ", "85001", "04013", born, None, False)

    enrolled_people = known_enrollments(
        spark,
        period("good"),
        period("with_a_time", start="2026-07-01T00:00:00Z"),
        period("american", start="07/01/2026"),
        period("no_end", until="20 June"),
        period("waived_without_end", until="20 June", waived=datetime(2026, 5, 15)),
        period("born_when"),
        period("child_born_when"),
        period("only_the_year"),
    )
    members = household_members(
        spark.createDataFrame(
            [
                *(
                    person(p, "1986-04-12")
                    for p in ("good", "with_a_time", "american", "no_end", "waived_without_end")
                ),
                person("born_when", "04/12/1986"),
                person("only_the_year", "1986"),  # Spark would make it the first of January
                person("child_born_when", "1986-04-12"),
                person("child_born_when", "2026-02-30", 1),
            ],
            MEMBER,
        ),
        enrolled_people,
    )
    found = {
        r["onboarding_period_id"]: r["field"] for r in unreadable_dates(enrolled_people, members).collect()
    }
    assert found == {
        "american": "effective_from",
        "no_end": "onboarding_until",
        "born_when": "date_of_birth",
        "child_born_when": "date_of_birth",
        "only_the_year": "date_of_birth",
    }
    ages = {r["insured_id"]: r["age"] for r in members.collect()}
    assert (ages["good0"], ages["with_a_time0"]) == (40, 40)
    assert ages["born_when0"] is None, "not the price of a baby"
    # Whoever has no end of the window has not decided, as far as we know.
    assert {r[0]: r["is_frozen"] for r in enrolled_people.collect()}["no_end"] is False


@spark_test
def test_only_undecided_or_unknown_enrollments_are_calculated(spark: SparkSession) -> None:
    past, future, day = datetime(2026, 5, 1), datetime(2026, 7, 1), date(2026, 5, 1)
    state = spark.createDataFrame(
        [
            ("open", False, future, day),
            ("new", False, future, day),
            ("late", True, past, day),
            ("done", True, past, day),
            ("just_decided", True, past, day),
            ("reopened", False, future, day),  # was decided, but HR gave this person more time
            ("replayed", False, past, day),  # open as of the replayed day, but decided in reality
            ("no_end", False, None, day),  # the last day of the window can't be read: to be reported
        ],
        "onboarding_period_id string, is_frozen boolean, decided_at timestamp, choice_date date",
    )
    known = spark.createDataFrame(
        [
            ("open", 1, False),
            ("done", 1, True),
            ("just_decided", 1, False),
            ("reopened", 1, True),
            ("replayed", 1, True),
            ("no_end", 1, False),
        ],
        "onboarding_period_id string, rank int, is_frozen boolean",
    )
    calculate, freeze = split_work(state, known, datetime(2026, 6, 1))
    assert ids(calculate) == {"open", "new", "late", "reopened", "no_end"}
    assert freeze is not None
    assert ids(freeze) == {"just_decided"}


def ids(rows: DataFrame) -> set[str]:
    return {r[0] for r in rows.select("onboarding_period_id").distinct().collect()}


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """ops.platform_state as a dictionary."""
    kept: dict[str, str] = {}
    for module in (delivery, job):
        monkeypatch.setattr(module, "set_state", kept.__setitem__)
        monkeypatch.setattr(module, "get_state", kept.get)
    return kept


def lists_of(spark: SparkSession, people: int, year: int = 2026) -> DataFrame:
    """Two plans for everybody. The people of 2026 are p0, p1 and so on."""
    rows = [(f"{'p' if year == 2026 else year}{i}", rank, year) for i in range(people) for rank in (1, 2)]
    return spark.createDataFrame(rows, "onboarding_period_id string, rank int, plan_year int")


def enrollments_left(spark: SparkSession, *names: str) -> DataFrame:
    return spark.createDataFrame([(n,) for n in names], "onboarding_period_id string")


@spark_test
def test_lists_of_removed_enrollments_go_away(spark: SparkSession) -> None:
    all_but_three = enrollments_left(spark, *(f"p{i}" for i in range(3, 10)))
    assert ids(removed(all_but_three, lists_of(spark, 10))) == {"p0", "p1", "p2"}


@spark_test
def test_losing_many_enrollments_at_once_stops_the_ranking(spark: SparkSession, state: dict) -> None:
    left = enrollments_left(spark, *(f"p{i}" for i in range(4, 10)))
    with pytest.raises(RuntimeError, match="plan year 2026: 4 of 10 enrollments"):
        removed(left, lists_of(spark, 10))


@spark_test
def test_a_large_year_does_not_hide_the_loss_of_a_small_one(spark: SparkSession, state: dict) -> None:
    known = lists_of(spark, 40).unionByName(lists_of(spark, 10, year=2027))
    left = enrollments_left(spark, *(f"p{i}" for i in range(40)))
    with pytest.raises(RuntimeError, match="plan year 2027: 10 of 10 enrollments"):
        removed(left, known)


@spark_test
def test_a_handful_of_people_may_all_go(spark: SparkSession) -> None:
    known = lists_of(spark, 10).unionByName(lists_of(spark, 9, year=2028))
    left = enrollments_left(spark, *(f"p{i}" for i in range(10)))
    assert ids(removed(left, known)) == {f"2028{i}" for i in range(9)}


@spark_test
def test_a_loss_that_somebody_accepted_does_not_stop_the_ranking(spark: SparkSession, state: dict) -> None:
    known, left = lists_of(spark, 10), enrollments_left(spark, *(f"p{i}" for i in range(4, 10)))
    delivery.accept_loss(
        "recommended lists", "all states", 2028, "Robin Smith", ["plan year 2028: 9 of 10 enrollments"]
    )
    with pytest.raises(RuntimeError, match="4 of 10"):
        removed(left, known)
    delivery.accept_loss(
        "recommended lists", "all states", 2026, "Robin Smith", ["plan year 2026: 4 of 10 enrollments"]
    )
    assert ids(removed(left, known)) == {"p0", "p1", "p2", "p3"}
    with pytest.raises(RuntimeError, match="7 of 10"):
        removed(enrollments_left(spark, "p7", "p8", "p9"), known)
    assert ids(removed(left, known)) == {"p0", "p1", "p2", "p3"}, "until the lists are published"
    with pytest.raises(RuntimeError, match=r"^plan year 2027: 10 of 10 enrollments"):
        removed(left, known.unionByName(lists_of(spark, 10, year=2027)))


def test_an_enrollment_without_a_list_is_reported_once(monkeypatch: pytest.MonkeyPatch, state: dict) -> None:
    """The job runs every hour. Who can't get a list today can't in an hour either."""
    reported: list[tuple] = []
    monkeypatch.setattr(job, "record_rejected", lambda *record: reported.append(record))

    def report(**problems: str) -> list[tuple]:
        reported.clear()
        job.report_new(problems)
        return [(reason, count) for _, _, reason, count, _ in reported]

    assert report() == []
    assert report(p1="no plan", p2="no plan", p3="no date") == [("no date", 1), ("no plan", 2)]
    assert report(p1="no plan", p2="no plan", p3="no date") == []
    assert report(p1="no plan", p3="no plan", p4="no plan") == [("no plan", 2)], "p3 has another reason now"
    assert "p3" in reported[0][-1], "the example is a new one"
    assert report(p1="no plan") == []
    assert report(p1="no plan", p4="no plan") == [("no plan", 1)], "solved, and now it happened again"


# ---------------------------------------------------------------------- households
MEMBER = (
    "period_id string, id string, type string, state string, zip_code string, fips_code string, date_of_birth string, "
    "anticipated_care_level string, is_smoker boolean"
)


def family(
    spark: SparkSession, *members: tuple[str, str | None], spouse: int | None = None, smokers: tuple = ()
) -> DataFrame:
    """Members as (date of birth, care level). The first one is the employee, the others are children."""
    rows = [
        (
            "p1",
            f"i{n}",
            "EMPLOYEE"
            if n == 0
            else "SPOUSE_OR_DOMESTIC_PARTNER"
            if n == spouse
            else "CHILD_OR_OTHER_DEPENDENT",
            "AZ",
            "85001" if n == 0 else "10001",
            "04013",
            born,
            care,
            n in smokers,
        )
        for n, (born, care) in enumerate(members)
    ]
    period = spark.createDataFrame(
        [("p1", date(2026, 7, 1))], "onboarding_period_id string, effective_from date"
    )
    return household_members(spark.createDataFrame(rows, MEMBER), period)


@spark_test
def test_age_counts_on_the_first_day_of_coverage(spark: SparkSession) -> None:
    found = family(
        spark, ("1986-07-01", None), ("1986-07-02", None), ("1940-01-01", None), ("2026-08-01", None)
    )
    ages = {r["insured_id"]: r["age"] for r in found.collect()}
    assert ages == {"i0": 40, "i1": 39, "i2": 65, "i3": 0}  # 65 is the oldest age with a price


@spark_test
def test_only_the_three_oldest_children_are_charged(spark: SparkSession) -> None:
    found = family(
        spark, ("1980-01-01", None), ("2004-01-01", None),  # 46 and 22: always charged
        ("2008-01-01", None), ("2010-01-01", None), ("2012-01-01", None), ("2014-01-01", None),
    )  # fmt: skip
    assert {r["age"]: r["people"] for r in paying_ages(found).collect()} == {
        46: 1,
        22: 1,
        18: 1,
        16: 1,
        14: 1,
    }


@spark_test
def test_parents_under_21_are_always_charged(spark: SparkSession) -> None:
    # Coverage starts on 1 July 2026: parents of 20 and 19, children of 3, 2, 1 and 0. The youngest child is free.
    births = ("2006-01-01", "2007-01-01", "2023-01-01", "2024-01-01", "2025-01-01", "2026-01-01")
    found = family(spark, *((b, None) for b in births), spouse=1)
    assert {r["age"]: r["people"] for r in paying_ages(found).collect()} == {20: 1, 19: 1, 3: 1, 2: 1, 1: 1}


@spark_test
def test_smokers_pay_the_tobacco_price_from_21(spark: SparkSession) -> None:
    # Both parents are 40 and only one of them smokes. The child of 18 smokes too, but is too young for that price.
    births = ("1986-01-01", "1986-02-01", "2008-01-01")
    found = family(spark, *((b, None) for b in births), spouse=1, smokers=(1, 2))
    paying = {(r["age"], r["pays_tobacco"]): r["people"] for r in paying_ages(found).collect()}
    assert paying == {(40, False): 1, (40, True): 1, (18, False): 1}


@spark_test
def test_a_household_has_one_address_and_at_most_six_care_levels(spark: SparkSession) -> None:
    many = [("1980-01-01", "EXTENSIVE"), ("1982-01-01", None), *[("2015-01-01", "ESSENTIAL")] * 6]
    row = households(family(spark, *many)).collect()[0]
    assert (row["zip_code"], row["oldest_age"]) == ("85001", 46)
    assert [row[f"care_level_{i}_count"] for i in range(1, 5)] == [4, 1, 0, 1]


# ---------------------------------------------------------------------- offers and ranking
def market(
    spark: SparkSession,
    plans: list[tuple],
    births: tuple[str, ...] = ("1986-01-01",),
    smokers: tuple = (),
    tobacco: float | None = None,
    no_price: tuple = (),
) -> DataFrame:
    """Plans as (id, metal, from, to, premium, medical expenses, risk, coverage). The employer pays $300 a month.

    A plan costs the same at every age, except for the pairs of plan and age in `no_price`.
    """
    period = spark.createDataFrame(
        [("p1", "e1", "r1", 2026, date(2026, 7, 1), 300, "MEDIUM", None, False, date(2026, 6, 10))],
        "onboarding_period_id string, employee_id string, employer_id string, plan_year int, effective_from date, "
        "allowance int, risk_tolerance string, decided_at timestamp, is_frozen boolean, choice_date date",
    )
    members = family(spark, *((born, "MODERATE") for born in births), smokers=smokers)
    ages = {r["age"] for r in members.collect()}
    prices = spark.createDataFrame(
        [
            (2026, "AZ", "85001", county, age, p[0], premium, tobacco)
            for p in plans
            for age in ages
            for county, premium in (("04013", float(p[4])), ("04021", 1.0))
            if (p[0], age) not in no_price
        ],
        "plan_year int, state_code string, zip_code string, fips_code string, age int, plan_id string, "
        "base_premium double, tobacco_premium double",
    )
    catalogue = spark.createDataFrame(
        [(p[0], 2026, p[1], p[2], p[3]) for p in plans],
        "plan_id string, plan_year int, metal_level string, available_from date, available_to date",
    )
    costs = spark.createDataFrame(
        [(p[0], 2026, 0, len(births), 0, 0, float(p[5]), float(p[6])) for p in plans],
        "plan_id string, plan_year int, care_level_1_count int, care_level_2_count int, care_level_3_count int, "
        "care_level_4_count int, medical_expenses double, risk double",
    )
    coverage = spark.createDataFrame(
        [(p[0], 2026, float(p[7])) for p in plans], "plan_id string, plan_year int, coverage_score double"
    )
    return offers(period, members, prices, catalogue, costs, coverage)


START = date(2025, 10, 15)


@spark_test
def test_costs_of_an_offer(spark: SparkSession) -> None:
    rows = {
        r["plan_id"]: r
        for r in market(
            spark,
            [
                ("A", "Silver", START, None, 500, 2000, 3000, 0),
                ("B", "Bronze", START, None, 250, 4000, 5000, 0),
            ],
        ).collect()
    }
    a, b = rows["A"], rows["B"]
    assert float(a["monthly_premium"]) == 500  # the price of the own county, not of the other one in this ZIP
    assert float(a["monthly_premium_after_allowance"]) == 200
    assert float(a["expected_yearly_cost"]) == 200 * 12 + 2000
    assert float(a["bad_year_cost"]) == 200 * 12 + 2000 + 3000
    assert float(b["monthly_premium_after_allowance"]) == 0  # an allowance is never paid out


@spark_test
@pytest.mark.parametrize(
    ("tobacco", "premium"),
    [(600.0, 1100), (None, 1000), (0.0, 1000)],  # 600 + 500, or twice 500 if the insurer has no such price
)
def test_who_smokes_pays_the_tobacco_price(spark: SparkSession, tobacco: float | None, premium: int) -> None:
    plan = ("A", "Silver", START, None, 500, 2000, 3000, 0)
    couple = ("1986-01-01", "1986-02-01")
    (offer,) = market(spark, [plan], births=couple, smokers=(1,), tobacco=tobacco).collect()
    assert float(offer["monthly_premium"]) == premium


@spark_test
def test_a_plan_without_a_price_for_somebody_is_no_offer(spark: SparkSession) -> None:
    # "gap" has no price for the child of 10. Without this rule it would look like the cheapest plan.
    plans = [("whole", "Silver", START, None, 500, 1, 1, 0), ("gap", "Silver", START, None, 400, 1, 1, 0)]
    found = market(spark, plans, births=("1986-01-01", "2016-01-01"), no_price=(("gap", 10),))
    assert {r["plan_id"]: float(r["monthly_premium"]) for r in found.collect()} == {"whole": 1000}


@spark_test
def test_only_plans_on_sale_that_day_and_allowed_at_that_age(spark: SparkSession) -> None:
    plans = [
        ("on_sale", "Silver", START, None, 500, 1, 1, 0),
        ("ended_that_day", "Silver", START, date(2026, 6, 10), 500, 1, 1, 0),
        ("ends_later", "Silver", START, date(2026, 6, 11), 500, 1, 1, 0),
        ("not_yet", "Silver", date(2026, 6, 11), None, 500, 1, 1, 0),
        ("under_30", "Catastrophic", START, None, 100, 1, 1, 0),
    ]
    assert {r["plan_id"] for r in market(spark, plans).collect()} == {"on_sale", "ends_later"}
    young = market(spark, plans, births=("2000-01-01",))
    assert {r["plan_id"] for r in young.collect()} == {"on_sale", "ends_later", "under_30"}


@spark_test
def test_ranking_labels_and_ties(spark: SparkSession) -> None:
    plans = [
        # id, metal, from, to, premium, expenses, risk, coverage
        ("cheap", "Bronze", START, None, 300, 9000, 9000, 1),
        ("solid", "Gold", START, None, 700, 1000, 500, 8),
        ("wide", "Silver", START, None, 900, 5000, 9000, 9),
        ("twin_b", "Silver", START, None, 600, 4000, 4000, 5),
        ("twin_a", "Silver", START, None, 600, 4000, 4000, 5),
        ("last", "Silver", START, None, 950, 9500, 9900, 0),
    ]
    rows = rank_offers(market(spark, plans), read_weights()).orderBy("rank").collect()
    assert len(rows) == 5
    assert rows[0]["plan_id"] == "solid"
    assert [r["rank"] for r in rows] == [1, 2, 3, 4, 5]
    assert {r["plans_compared"] for r in rows} == {6}
    labels = {r["plan_id"]: r["label"] for r in rows}
    assert labels["solid"] == "Balanced fit"  # leads on yearly cost and on a bad year
    assert labels["cheap"] == "Lowest premium"
    assert labels["wide"] == "Best coverage"
    assert labels["twin_a"] == "Strong all-rounder"
    coverage = {p[0]: p[-1] for p in plans}
    assert {
        r["plan_id"]: r["coverage_score"] for r in rows
    }.items() <= coverage.items()  # passed on unchanged
    assert len(set(rows[0].asDict())) == len(rows[0]), "a column name is used twice"
    order = [r["plan_id"] for r in rows]
    assert order.index("twin_a") + 1 == order.index("twin_b")  # equal in everything: the plan ID decides
    for r in rows:
        total = sum(r[f"{m}_points"] * w for m, w in read_weights()["MEDIUM"].items())
        assert r["total_score"] == pytest.approx(total, abs=1e-5)
    assert set(MEASURES) == {"premium", "yearly_cost", "bad_year", "coverage"}


@spark_test
@pytest.mark.parametrize(
    ("coverage", "label"),
    [(2, "Strong all-rounder"), (0, "Among the five best")],
    ids=["even", "weak on one"],
)
def test_all_rounders_are_good_at_everything(spark: SparkSession, coverage: int, label: str) -> None:
    # Of three plans the second one has 0.5 points. "middle" is second on both costs and on the premium. On coverage
    # it is second with a score of 2, and last with a score of 0.
    plans = [
        ("cheap", "Bronze", START, None, 300, 9000, 9000, 1),
        ("solid", "Gold", START, None, 700, 1000, 500, 8),
        ("middle", "Silver", START, None, 400, 5000, 3000, coverage),
    ]
    rows = rank_offers(market(spark, plans), read_weights()).collect()
    assert {r["plan_id"]: r["label"] for r in rows}["middle"] == label


@spark_test
def test_an_open_list_has_no_moment_of_decision(spark: SparkSession) -> None:
    plan = ("A", "Silver", START, None, 500, 2000, 3000, 0)
    closes = F.lit("2026-07-01 05:00:00").cast("timestamp")
    offer = market(spark, [plan]).withColumn("decided_at", closes)
    (still_open,) = rank_offers(offer, read_weights()).collect()
    (decided,) = rank_offers(offer.withColumn("is_frozen", F.lit(True)), read_weights()).collect()
    assert still_open["decided_at"] is None
    assert still_open["choice_date"] is None, "it would be the day on which the list last changed, not today"
    assert decided["decided_at"] == datetime(2026, 7, 1, 5)
    assert decided["choice_date"] == date(2026, 6, 10)
