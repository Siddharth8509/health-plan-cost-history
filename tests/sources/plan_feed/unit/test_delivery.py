"""The rules for a vendor delivery. Each test spoils one thing in a delivery that is otherwise right."""

from __future__ import annotations

import csv
import io
from datetime import date

import pytest

from src.sources.plan_feed import delivery as rules
from src.sources.plan_feed.delivery import Delivery, check, date_problem, deliveries, delivery_before, parts
from src.sources.plan_feed.schema import FILES
from src.utils.object_store import StoredFile
from tests.sources.plan_feed.vendor_files import LIMITS, addresses, delivery, plan, text


def stored(key: str) -> StoredFile:
    return StoredFile(key=key, etag="abc", size=1)


def rows(content: bytes) -> list[dict]:
    return list(csv.DictReader(io.StringIO(content.decode())))


# ---------------------------------------------------------------------- where the files are
def test_the_path_says_when_for_which_year_and_state():
    found = Delivery.of(stored("plan_feed/2026-10-15/2027/AZ/plans.csv"))
    assert found is not None
    assert (found.delivered, found.year, found.state, found.name) == (date(2026, 10, 15), 2027, "AZ", "plans")


@pytest.mark.parametrize(
    "key",
    ["plan_feed/2027/AZ/plans.csv", "plan_feed/2026-10-15/2027/Arizona/plans.csv", "plan_feed/2026-10-15/2027/AZ/plans.xlsx",
     "plan_feed/2026-02-31/2027/AZ/plans.csv"],
)  # fmt: skip
def test_a_file_in_the_wrong_place_is_not_a_delivery(key):
    assert Delivery.of(stored(key)) is None


@pytest.mark.parametrize(
    ("file", "message"),
    [
        ("plan_feed/oops.csv", "Unexpected file"),
        ("plan_feed/2026-10-15/2027/AZ/dental_plans.csv", "Unknown vendor file"),
    ],
)
def test_unexpected_files_stop_everything(file, message):
    """Somebody reads this at night, so it names the command that helps."""
    with pytest.raises(RuntimeError, match=message) as stopped:
        deliveries([stored("plan_feed/2026-10-15/2027/AZ/plans.csv"), stored(file)])
    assert str(stopped.value).endswith(f'tools-job tools.check_delivery --set-aside "{file}"')


@pytest.mark.parametrize(
    ("day", "newest", "problem"),
    [
        ("2026-12-22", "2026-10-15", None),
        ("2026-12-22", "2026-12-22", None),  # another state, or the rest of a load that stopped halfway
        ("2026-12-23", None, None),  # stored by somebody who lives where tomorrow has begun
        ("2026-12-24", None, "dated 2026-12-24, and today is 2026-12-22"),
        ("2027-12-20", "2026-10-15", "dated 2027-12-20, and today is 2026-12-22"),
        ("2026-10-01", "2026-10-15", "older than the delivery of 2026-10-15, which is already loaded"),
    ],
)
def test_the_newest_date_wins_so_it_has_to_be_a_possible_one(day, newest, problem):
    found = date_problem(
        date.fromisoformat(day), newest and date.fromisoformat(newest), today=date(2026, 12, 22)
    )
    assert found == problem if problem is None else str(found).startswith(problem)


def test_after_a_wrong_year_the_message_says_how_to_go_on():
    found = date_problem(date(2026, 12, 22), date(2027, 12, 20), today=date(2026, 12, 22))
    assert str(found).startswith("older than the delivery of 2027-12-20, which is already loaded")
    assert str(found).endswith("spark-job src/sources/plan_feed/job_take_back.py 2027-12-20")


def test_one_command_is_enough_for_a_whole_folder_in_the_wrong_place():
    wrong = [f"plan_feed/2027-03-01/2027/Arizona/{name}.csv" for name in ("counties", "plans", "pricings")]
    with pytest.raises(RuntimeError, match="and 2 more") as stopped:
        deliveries(map(stored, wrong))
    assert str(stopped.value).endswith('--set-aside "plan_feed/2027-03-01/2027/Arizona"')


def test_the_delivery_before_is_the_newest_older_one_that_is_complete():
    complete = [
        f"plan_feed/{day}/{year}/{state}/{name}.csv"
        for day, year, state in (
            ("2025-10-15", 2026, "AZ"),
            ("2026-06-01", 2026, "AZ"),
            ("2026-07-01", 2026, "TX"),
            ("2026-10-15", 2027, "AZ"),
        )
        for name in FILES
    ]
    files = deliveries(map(stored, [*complete, "plan_feed/2026-08-01/2026/AZ/plans.csv"]))
    assert set(parts(files, date(2026, 10, 15))) == {(2027, "AZ")}

    def before(*moment: int) -> set[str]:
        return {str(d.delivered) for d in delivery_before(files, date(*moment), 2026, "AZ").values()}

    assert before(2026, 9, 1) == {"2026-06-01"}, (
        "the one of August is not complete, the one of July is for another state"
    )
    assert before(2026, 6, 1) == {"2025-10-15"}
    assert before(2025, 10, 15) == set()


# ---------------------------------------------------------------------- one delivery
def test_a_good_delivery_has_nothing_to_complain_about():
    report = check(delivery(), None)
    assert (report.blocks, report.losses, report.look_at) == ([], [], [])
    assert "10 plans" in report.facts[0]


def test_a_missing_file_blocks():
    files = delivery()
    del files["counties"]
    assert check(files, None).blocks == ["files missing: counties"]


def test_new_and_missing_columns_block():
    renamed = delivery()["issuers"].replace(b"logo_path", b"logo_url")
    first, second = check(delivery(issuers=renamed), None).blocks
    assert "new columns ['logo_url']" in first
    assert "missing columns ['logo_path']" in second


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (lambda b: b.split(b"\n")[0] + b"\n", "zip_counties: the file has no lines"),
        (lambda b: b[: len(b) - 10], "zip_counties: 1 lines have too few or too many values"),
        (lambda b: b + b'x,"AZ01,04013,8', "too few or too many values"),
        (lambda b: b + b"\xff\xfe", "zip_counties: this can't be read as a CSV file"),
    ],
    ids=["only the header", "cut off in a line", "cut off inside quotes", "not text"],
)
def test_a_file_that_was_cut_off_blocks(body, message):
    files = delivery()
    (found,) = check({**files, "zip_counties": body(files["zip_counties"])}, None).blocks
    assert message in found


@pytest.mark.parametrize(
    ("name", "rows", "message"),
    [
        ("pricings", [{"plan_id": "P00", "rating_area_id": "AZ01", "age_40": 1}], "9 plans have no price, for example P01"),
        ("pricings", [{"plan_id": f"P{n:02d}", "rating_area_id": "AZ01", "age_40": 0} for n in range(10)], "10 plans have no price"),
        ("pricings", [{"plan_id": f"P{n:02d}", "rating_area_id": "AZ02", "age_40": 1} for n in range(10)], "10 plans have no price at any address where they are sold"),
        ("service_area_zip_counties", [{"service_area_id": "S9", "county_id": "1", "zip_code_id": "2"}], "10 plans are sold at no address"),
        ("plans", [plan(n, level="tin") for n in range(10)], "none of the 10 plans has a level and yearly limits"),
    ],
)  # fmt: skip
def test_plans_that_nobody_could_buy_block(name, rows, message):
    (found,) = check(delivery(**{name: text(name, rows)}), None).blocks
    assert message in found


def test_plans_that_we_leave_out_need_no_price():
    plans = [plan(0), plan(1, covered_ages="Allows Child-Only"), plan(2, level="tin")]
    prices = [{"plan_id": "P00", "rating_area_id": "AZ01", "age_40": 1}]
    report = check(delivery(plans=text("plans", plans), pricings=text("pricings", prices)), None)
    assert report.blocks == []
    assert report.look_at == [
        "plans: 1 without a readable level, deductible or yearly maximum, for example P02. Refused"
    ]


@pytest.mark.parametrize(
    ("name", "column", "value", "should_be"),
    [
        ("pricings", "age_64_tobacco", "N/A", "an amount"),
        ("pricings", "age_41", "1,234.50", "an amount"),
        ("pricings", "age_41", "123456789.00", "an amount"),
        ("plans", "effective_date", "01/01/2027", "a date"),
        ("plans", "expiration_date", "2027-02-30", "a date"),
        ("plans", "updated_at", "yesterday", "a moment"),
        ("plans", "network_size", "1,200", "a whole number"),
        ("plans", "coinsurance", "20%", "a number"),
        ("plans", "hsa_eligible", "maybe", "yes or no"),
    ],
)
def test_a_value_that_silver_could_not_convert_blocks(name, column, value, should_be):
    """In bronze it would be too late: the cleaning would stop at it every night, until somebody takes the delivery back."""
    whole = delivery()
    files = {**whole, name: text(name, [{**line, column: value} if n == 0 else line for n, line in enumerate(rows(whole[name]))])}  # fmt: skip
    (found,) = check(files, whole).blocks
    assert found.startswith(f"{name}: 1 values can't be read, in {column}. For example {column} of P00")
    assert found.endswith(f"is {value!r}, and should be {should_be}")


def test_many_values_that_nobody_can_read_are_one_message():
    bad = [plan(n, network_size="1,200", hsa_eligible="maybe") for n in range(10)]
    (found,) = check(delivery(plans=text("plans", bad)), None).blocks
    assert found.startswith("plans: 20 values can't be read, in hsa_eligible, network_size. For example hsa_eligible of P00")  # fmt: skip


def test_values_as_the_vendor_writes_them_are_fine():
    good = plan(
        0, hsa_eligible="TRUE", network_size="5737", coinsurance="0", actuarial_value="0.57", effective_date="2026-01-01",
        expiration_date="", updated_at="2025-10-15T06:00:00Z", cms_quality_ratings_overall="3",
    )  # fmt: skip
    assert check(delivery(1, plans=text("plans", [good])), None).blocks == []


def test_text_that_nobody_can_read_is_pointed_out():
    lonely = {
        "id": "P00",
        "service_area_id": "S1",
        "level": "silver",
        **LIMITS,
        "specialist": "In-Network: ask your broker / Out-of-Network: x",
    }
    report = check(delivery(1, plans=text("plans", [lonely])), None)
    assert report.blocks == []
    assert any("1 of 1 different benefit texts are not understood" in line for line in report.look_at)


def test_lines_that_contradict_each_other_are_all_refused():
    # P00 costs 400 in one line and 500 in another. Nobody knows which one is right, so P00 has no price.
    # P01 has the same line twice, which is no problem.
    price = {"rating_area_id": "AZ01", "age_40": 400}
    rows = [
        {"plan_id": "P00", **price},
        {"plan_id": "P00", **price, "age_40": 500},
        {"plan_id": "P01", **price},
        {"plan_id": "P01", **price},
    ]
    report = check(delivery(2, pricings=text("pricings", rows)), None)
    assert report.look_at[0] == "pricings: 0 lines without a key and 1 repeated lines will be refused"
    assert (
        "1 times two lines say something different about the same thing, for example P00 AZ01"
        in report.look_at[1]
    )
    assert report.blocks == ["plans: 1 plans have no price, for example P00"]


# ---------------------------------------------------------------------- compared with the last one
def test_losing_many_plans_stops_and_losing_one_is_pointed_out():
    report = check(delivery(6), delivery(10))
    assert "4 of 10 plans (40.0%) disappeared" in report.losses[0]
    assert report.stops()
    report = check(delivery(9), delivery(10))
    assert (report.stops(), report.look_at) == ([], ["plans: withdrawn P09"])


def test_plans_that_became_unreadable_count_as_lost():
    # All ten plans are there, but the vendor writes the level of four of them in another way.
    rows = [plan(n, level="tin" if n < 4 else "silver") for n in range(10)]
    report = check(delivery(plans=text("plans", rows)), delivery())
    assert "4 of 10 plans (40.0%) disappeared" in report.losses[0]


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("zip_counties", "zip_counties: 17 lines, against 20 last time (15.0% fewer)"),
        (
            "service_area_zip_counties",
            "service_area_zip_counties: 13 lines, against 20 last time (35.0% fewer)",
        ),
    ],
)
def test_far_fewer_addresses_stop_the_load(name, message):
    # 3 of 20 addresses are missing: too many for geography. Where plans are sold may change a little more.
    keep = 17 if name == "zip_counties" else 13
    column = {"rating_area_id": "AZ01"} if name == "zip_counties" else {"service_area_id": "S1"}
    fewer = text(name, [{**column, **a} for a in addresses(keep)])
    report = check(delivery(**{name: fewer}), delivery())
    assert report.blocks == []
    assert any(message in line for line in report.losses)
    assert report.stops()


def test_addresses_without_a_rating_area_are_noticed_in_a_first_delivery_too():
    # Nothing to compare with, but 3 of the 20 addresses where plans are sold have no price: 15%.
    fewer = text("zip_counties", [{"rating_area_id": "AZ01", **a} for a in addresses(17)])
    (found,) = check(delivery(zip_counties=fewer), None).losses
    assert "3 of 20 addresses where plans are sold are missing (15.0%)" in found


def test_a_jump_in_price_is_pointed_out():
    assert check(delivery(price=440), delivery(price=400)).look_at == []
    assert "+50% on average" in check(delivery(price=600), delivery(price=400)).look_at[0]


def test_an_older_layout_of_the_last_delivery_is_no_problem():
    before = delivery()
    before["plans"] = before["plans"].replace(b"standardized_plan", b"something_old")
    assert check(delivery(), before).stops() == []


# ---------------------------------------------------------------------- accepting a loss
@pytest.fixture
def state(monkeypatch) -> dict[str, str]:
    """ops.platform_state as a dictionary."""
    kept: dict[str, str] = {}
    monkeypatch.setattr(rules, "set_state", kept.__setitem__)
    monkeypatch.setattr(rules, "get_state", kept.get)
    return kept


def test_somebody_can_accept_a_loss_but_never_a_block():
    report = check(delivery(6), delivery(10))
    assert report.stops(accepted=True) == []
    files = delivery(6)
    del files["counties"]
    assert check(files, delivery(10)).stops(accepted=True) == ["files missing: counties"]


def test_an_acceptance_counts_once_and_for_one_delivery(state):
    june = date(2026, 6, 1)
    rules.accept_loss(june, "AZ", 2026, "Robin", ["4 of 10 plans"])
    accepted = rules.accepted_loss(june, "AZ", 2026)
    assert accepted is not None
    assert (accepted["by"], accepted["losses"]) == ("Robin", ["4 of 10 plans"])
    assert rules.accepted_loss(june, "TX", 2026) is None
    assert rules.accepted_loss(date(2026, 7, 1), "AZ", 2026) is None

    rules.use_acceptance(june, "AZ", 2026)
    assert rules.accepted_loss(june, "AZ", 2026) is None
    assert "Robin" in state["accepted_loss 2026-06-01 AZ 2026"], "who said so stays on record"
