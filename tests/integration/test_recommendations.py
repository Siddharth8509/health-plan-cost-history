"""Pipeline 2 from the vendor's files to the application's database, including files that are wrong."""

from __future__ import annotations

import csv
import io
import shlex
import sys
import time
from datetime import date
from uuid import UUID

import pytest

from src.pipelines.recommendations import job_publish_recommendations, losses
from src.sources.plan_feed import job_bronze_plan_feed, rebuild
from src.sources.plan_feed.delivery import accept_loss, accepted_loss
from src.sources.plan_feed.schema import FILES
from src.utils import object_store, settings
from src.utils.postgres import execute
from src.utils.run_log import note_announced, unannounced
from src.utils.spark import current_snapshot, session
from tools import check_delivery

pytestmark = pytest.mark.integration
BRONZE = "src.sources.plan_feed.job_bronze_plan_feed"
SILVER = (
    "src.sources.plan_feed.job_silver_plans",
    "src.sources.plan_feed.job_silver_benefit_design",
    "src.sources.plan_feed.job_silver_plan_pricing",
)
CHECK = "src.quality.job_check_plan_counts"
COSTS = "src.pipelines.expected_oop.job_gold_expected_oop"
CATALOGUE = "src.pipelines.plan_catalogue.job_gold_plan_catalogue"
PUBLISH = "src.pipelines.recommendations.job_publish_recommendations"
LAST_2027 = "plan_feed/2026-10-15/2027/AZ"


@pytest.fixture(scope="module")
def recommended(platform):
    """The first load, and lists that also know what other tests changed in the HR data since."""
    platform.recommendations()
    return platform


def last_file(name: str) -> bytes:
    """A file of the vendor's delivery for Arizona and 2027."""
    return object_store.get(f"{LAST_2027}/{name}.csv")


def lines_of(name: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(last_file(name).decode())))


def as_csv(name: str, lines: list[dict]) -> bytes:
    text = io.StringIO()
    writer = csv.DictWriter(text, FILES[name], lineterminator="\n")
    writer.writeheader()
    writer.writerows(lines)
    return text.getvalue().encode()


def deliver(day: str, **changed: bytes) -> str:
    """The vendor sends Arizona 2027 once more, with some files changed. Returns where the files are."""
    for name in FILES:
        object_store.put(f"plan_feed/{day}/2027/AZ/{name}.csv", changed.get(name) or last_file(name))
    return f"plan_feed/{day}/"


def gold_versions() -> dict[str, int | None]:
    """The current version of everything that people see of the plans."""
    tables = ("medical_plans", "plan_benefits_standardized", "plan_pricing_zip", "expected_oop")
    return {table: current_snapshot(session("test"), f"gold.{table}") for table in tables}


def published(platform) -> list[tuple]:
    return platform.ask_hr(
        "SELECT onboarding_period_id::text, rank, plan_id, plan_year FROM serving.plan_recommendations"
    )


def test_a_corrected_delivery_closes_the_one_before(recommended):
    """A state whose files came again unchanged keeps its first delivery. The other one has a new version."""
    rows = recommended.lake(
        """SELECT state, _is_active active, CAST(_valid_from AS date) f, year(_valid_to) y, count(*) n
           FROM lakehouse.bronze.cdc_plans WHERE year = 2026 GROUP BY 1, 2, 3, 4 ORDER BY 1, 3"""
    )
    versions: dict[str, list[tuple]] = {}
    for r in rows:
        versions.setdefault(r.state, []).append((str(r.f), r.y, r.active))
    unchanged = [("2025-10-15", 9999, True)]
    corrected = [("2025-10-15", 2026, False), ("2026-06-01", 9999, True)]
    assert corrected in versions.values()
    assert all(v in (unchanged, corrected) for v in versions.values())
    first = [f.key for f in object_store.list_files("plan_feed/2025-10-15/") if f.key.endswith("/plans.csv")]
    sent = sum(len(list(csv.DictReader(io.StringIO(object_store.get(key).decode())))) for key in first)
    assert sum(r.n for r in rows if str(r.f) == "2025-10-15") == sent, "nothing of the first delivery is lost"


def test_every_list_has_up_to_five_different_plans_that_are_sold_that_year(recommended):
    lists: dict[str, list[tuple]] = {}
    for period, rank, plan, year in published(recommended):
        lists.setdefault(period, []).append((rank, plan, year))
    assert len(lists) > 30
    for rows in lists.values():
        assert sorted(r[0] for r in rows) == list(range(1, len(rows) + 1))
        assert len(rows) <= 5
        assert len({r[1] for r in rows}) == len(rows)
    known = {
        (r.plan_id, r.plan_year)
        for r in recommended.lake("SELECT plan_id, plan_year FROM lakehouse.gold.medical_plans")
    }
    assert {(plan, year) for rows in lists.values() for _, plan, year in rows} <= known


def test_the_application_sees_exactly_what_gold_has(recommended):
    gold = recommended.lake(
        "SELECT onboarding_period_id p, rank, plan_id, plan_year FROM lakehouse.gold.plan_recommendations"
    )
    assert {tuple(r) for r in gold} == set(published(recommended))


def online_rows(platform) -> dict[tuple, tuple]:
    """Every row that the application sees: who wrote it last, and its content."""
    rows = platform.ask_hr("SELECT xmin::text, r.* FROM serving.plan_recommendations r")
    return {(r[1], r[2]): (r[0], r[3:]) for r in rows}


def publish_again(platform) -> tuple[int, int, int]:
    """As after a crash between the two databases: the lists are online, but the run log doesn't know it yet.

    Returns the rows inserted, updated and deleted, as the run log has them.
    """
    execute(
        settings.ops_db(),
        "UPDATE ops.watermark SET value = 0 WHERE pipeline = 'recommendations' AND layer = 'serving'",
    )
    changed = platform.job(PUBLISH)
    [counts] = platform.ask_log(
        """SELECT rows_inserted, rows_updated, rows_deleted FROM ops.job_run
           WHERE pipeline = 'recommendations' AND layer = 'serving' ORDER BY id DESC LIMIT 1"""
    )
    assert changed == sum(counts)
    return counts


def test_only_the_rows_that_differ_are_published(recommended):
    before = online_rows(recommended)
    lost, wrong, *_ = sorted(before)
    recommended.hr(
        "DELETE FROM serving.plan_recommendations WHERE (onboarding_period_id, rank) = (%s, %s)", lost
    )
    recommended.hr(
        "UPDATE serving.plan_recommendations SET label = 'Wrong', coverage_score = NULL WHERE (onboarding_period_id, rank) = (%s, %s)",
        wrong,
    )
    recommended.hr(
        """INSERT INTO serving.plan_recommendations
           SELECT (json_populate_record(r, '{"onboarding_period_id": "00000000-0000-0000-0000-000000000000"}')).*
           FROM serving.plan_recommendations r WHERE (onboarding_period_id, rank) = (%s, %s)""",
        wrong,
    )
    assert publish_again(recommended) == (1, 1, 1)
    after = online_rows(recommended)
    assert {key: content for key, (_, content) in after.items()} == {
        key: content for key, (_, content) in before.items()
    }
    assert {key for key in after if after[key][0] != before[key][0]} == {lost, wrong}, (
        "nobody wrote the others"
    )

    assert publish_again(recommended) == (0, 0, 0)
    assert online_rows(recommended) == after


def test_the_first_publication_does_not_read_the_table_again_for_every_row(recommended):
    """After the first load Postgres knows that this table is empty. It took that for a reason to read the whole table
    again for every row that it added: 67 seconds for 86,000 rows. This counts how often it started to read, because
    seconds say more about the computer than about the query."""

    def read_and_added() -> tuple[int, int]:
        [counts] = recommended.ask_hr(
            "SELECT seq_scan, n_tup_ins FROM pg_stat_all_tables WHERE relid = 'serving.plan_recommendations'::regclass"
        )
        return counts

    before = {key: content for key, (_, content) in online_rows(recommended).items()}
    invented = [
        (UUID(int=n), rank, "a plan", 2026, 1, 1, 1, 1, 1, "Balanced fit", "2026-06-01 12:00:00+00", False)
        for n in range(2_000)
        for rank in range(1, 6)
    ]
    empty = "TRUNCATE serving.plan_recommendations; ANALYZE serving.plan_recommendations"
    try:
        recommended.hr(empty)
        read, added = read_and_added()
        changes = job_publish_recommendations.publish(job_publish_recommendations.as_csv(invented))
        deadline = time.monotonic() + 60
        while read_and_added()[1] < added + len(invented):  # Postgres adds up when the connection has ended
            assert time.monotonic() < deadline
            time.sleep(0.1)
        read = read_and_added()[0] - read
    finally:
        recommended.hr(empty)
        assert publish_again(recommended) == (len(before), 0, 0)
    assert {key: content for key, (_, content) in online_rows(recommended).items()} == before
    assert changes.inserted == len(invented)
    assert read < 20, "once to count, to delete and to update, and not for every row"


def newest_run(platform, layer: str) -> tuple:
    return platform.ask_log(
        """SELECT status, message FROM ops.job_run WHERE pipeline = 'recommendations' AND layer = %s
           ORDER BY id DESC LIMIT 1""",
        (layer,),
    )[0]


def test_the_ranking_waits_until_costs_and_plans_are_from_the_same_delivery(recommended):
    """As if the catalogue had failed after the new costs were written."""
    move = """UPDATE ops.watermark SET value = value + %s WHERE pipeline = 'plan_feed' AND layer = 'gold'
              AND table_name = 'plan_pricing_zip'"""
    execute(settings.ops_db(), move, (-1,))
    try:
        assert recommended.recommendations() == 0
        status, message = newest_run(recommended, "gold")
        assert (status, message) == (
            "skipped",
            "Waits for plan_pricing_zip: expected_oop is already from a newer delivery",
        )
    finally:
        execute(settings.ops_db(), move, (1,))
    recommended.recommendations()
    assert newest_run(recommended, "gold")[0] == "success"


def test_running_again_changes_nothing(recommended):
    assert recommended.plans() == 0
    assert recommended.recommendations() == 0


def test_bad_lines_are_refused_and_the_good_ones_arrive(recommended):
    lines = lines_of("plans")
    twice, without_key = dict(lines[0]), {**lines[1], "id": ""}
    contradicts = {**lines[2], "display_name": "Another name"}
    deliver("2026-11-20", plans=as_csv("plans", [*lines, twice, without_key, contradicts]))

    recommended.plans()
    refused = recommended.ask_log(
        "SELECT reason, row_count FROM ops.rejected_rows WHERE table_name = 'cdc_plans'"
    )
    assert sorted(refused) == [
        ("different lines for the same key", 2),
        ("no key", 1),
        ("same line twice in one file", 1),
    ]
    active = recommended.lake(
        "SELECT count(*) n FROM lakehouse.bronze.cdc_plans WHERE state = 'AZ' AND year = 2027 AND _is_active"
    )
    assert active[0].n == len(lines) - 1, "nobody knows which of the two contradicting lines is right"


def refused_delivery(platform, day: str, message: str, **changed: bytes) -> None:
    """Stores a delivery that must be refused as a whole, checks that, and takes it away again."""
    before = gold_versions()
    folder = deliver(day, **changed)
    try:
        with pytest.raises(RuntimeError, match="nothing of it was loaded") as stopped:
            platform.job(BRONZE)
        assert message in str(stopped.value)
        assert platform.ask_log("SELECT 1 FROM ops.loaded_file WHERE path LIKE %s", (f"{folder}%",)) == []
        [(passed, details)] = platform.ask_log(
            """SELECT passed, details::text FROM ops.data_check WHERE check_name = 'delivery_complete'
               ORDER BY id DESC LIMIT 1"""
        )
        assert not passed
        assert day in details
        assert gold_versions() == before
    finally:
        object_store.delete_prefix(folder)


def test_a_file_with_an_unknown_column_stops_the_load(recommended):
    header, rest = last_file("plans").split(b"\n", 1)
    refused_delivery(
        recommended, "2026-11-21", "plans: new columns ['surprise']", plans=header + b",surprise\n" + rest
    )


def test_an_older_delivery_does_not_replace_a_newer_one(recommended):
    refused_delivery(recommended, "2026-10-20", "older than the delivery of 2026-11-20")


def test_a_loaded_file_never_changes(recommended):
    path = f"{LAST_2027}/issuers.csv"
    original = object_store.get(path)
    object_store.put(path, original.replace(b"\n", b" \n"))
    try:
        with pytest.raises(RuntimeError, match="was loaded before, and now has other content"):
            recommended.job(BRONZE)
    finally:
        object_store.put(path, original)


def test_a_file_in_the_wrong_place_stops_the_load_until_the_command_in_the_message(recommended, monkeypatch):
    path = "plan_feed/2026-11-21/2027/AZ/read me.txt"
    deliver("2026-11-21", plans=b"this delivery is refused as well")
    object_store.put(path, b"hello")
    try:
        with pytest.raises(RuntimeError, match="Unexpected file") as stopped:
            recommended.job(BRONZE)
        command = shlex.split(str(stopped.value).split("tools.check_delivery ")[1])
        monkeypatch.setattr(sys, "argv", ["check_delivery", *command])
        assert check_delivery.main() == 0
        assert object_store.get(f"refused/{path}") == b"hello"
        assert len(object_store.list_files("plan_feed/2026-11-21/")) == len(FILES), "only that file is gone"

        with pytest.raises(RuntimeError, match="is refused"):
            recommended.job(BRONZE)
        monkeypatch.setattr(sys, "argv", ["check_delivery", "--set-aside", "2026-11-21"])
        assert check_delivery.main() == 0
        assert recommended.job(BRONZE) == 0, "and the nights go on as before"
    finally:
        object_store.delete_prefix("plan_feed/2026-11-21/")
        object_store.delete_prefix("refused/")


def give_more_time(platform) -> str:
    """HR opens the enrollment of somebody who never chose again, with one dollar a month. Returns which one."""
    [(period,)] = platform.ask_hr(
        """SELECT p.id::text FROM app.onboarding_period p JOIN serving.plan_recommendations r
               ON r.onboarding_period_id = p.id AND r.rank = 1 AND r.is_frozen
           WHERE p.type = 'SHOPPING' AND NOT EXISTS (
               SELECT 1 FROM app.benefit b WHERE b.period_id = p.id AND b.submitted_at IS NOT NULL)
           ORDER BY p.id LIMIT 1"""
    )
    platform.hr(
        """UPDATE app.onboarding_period SET onboarding_until = '2099-12-31', waived_at = NULL, is_waived = false,
                  allowance = 1, updated_at = now() WHERE id = %s""",
        (period,),
    )
    return period


def online_list(platform, period: str) -> list[tuple]:
    return platform.ask_hr(
        "SELECT * FROM serving.plan_recommendations WHERE onboarding_period_id = %s ORDER BY rank", (period,)
    )


def test_a_cut_off_file_is_refused_and_changes_in_hr_are_still_ranked(recommended):
    addresses = lines_of("zip_counties")
    half = as_csv("zip_counties", addresses[: len(addresses) // 2])
    refused_delivery(
        recommended, "2026-11-22", "zip_counties: 7 lines, against 14 last time", zip_counties=half
    )

    # HR gives somebody who never chose more time and one dollar a month. That is ranked with the last good plans.
    period = give_more_time(recommended)
    recommended.capture(1)
    recommended.history()
    recommended.recommendations()
    rows = recommended.lake(
        f"""SELECT is_frozen, decided_at, monthly_premium p, monthly_premium_after_allowance a
            FROM lakehouse.gold.plan_recommendations WHERE onboarding_period_id = '{period}'"""
    )
    assert rows
    assert all(not r.is_frozen and r.decided_at is None and r.p - r.a == 1 for r in rows)
    online = recommended.ask_hr(
        "SELECT is_frozen FROM serving.plan_recommendations WHERE onboarding_period_id = %s", (period,)
    )
    assert online == [(False,)] * len(rows)


def test_one_unreadable_birth_date_stops_nobody_else(recommended):
    """The dates in the HR database are text. The person keeps the list, and it is reported once."""
    period = give_more_time(recommended)
    [insured, born] = recommended.ask_hr(
        "SELECT id, date_of_birth FROM app.insured WHERE period_id = %s ORDER BY id LIMIT 1", (period,)
    )[0]

    def rank_with(date_of_birth: str, changes: int = 1) -> int:
        """HR saves this birth date, and everything runs. Returns how often it was reported until now."""
        recommended.hr(
            "UPDATE app.insured SET date_of_birth = %s, updated_at = now() WHERE id = %s",
            (date_of_birth, insured),
        )
        recommended.capture(changes)
        recommended.history()
        recommended.recommendations()
        [(reported,)] = recommended.ask_log(
            """SELECT count(*) FROM ops.rejected_rows WHERE reason LIKE 'a birth date is not written like%%'
               AND example LIKE %s""",
            (f"%{period}%",),
        )
        return reported

    assert rank_with(born + " ", changes=2) == 0, "a space behind the date does no harm"
    before = online_list(recommended, period)
    assert before
    try:
        somebody_else = give_more_time(recommended)
        assert rank_with("04/12/1986", changes=2) == 1
        assert online_list(recommended, period) == before
        assert not any(
            row[-1]
            for row in recommended.ask_hr(
                "SELECT is_frozen FROM serving.plan_recommendations WHERE onboarding_period_id = %s",
                (somebody_else,),
            )
        ), "the others go on"
        assert rank_with("04/13/1986") == 1, "an hour later it is no news"
    finally:
        rank_with(born)
    assert [row[1:3] for row in online_list(recommended, period)] == [row[1:3] for row in before]


def test_gold_takes_nothing_from_a_delivery_that_failed_the_check(recommended):
    """The files are complete, but after cleaning far too few plans are left."""
    before = gold_versions()
    lines = lines_of("plans")
    renamed = {**lines[0], "display_name": "Renamed in November"}
    deliver("2026-11-24", plans=as_csv("plans", [renamed, *lines[1:]]))
    # As if the last good delivery had a thousand plans.
    execute(
        settings.ops_db(),
        """INSERT INTO ops.data_check (check_name, table_name, passed, checked_count, failed_count, details)
           VALUES ('plan_counts', 'dim_plans', true, 1, 0, '{"counts": {"AZ 2027": 1000}}')""",
    )
    recommended.job(BRONZE)
    for module in SILVER:
        recommended.job(module)
    with pytest.raises(RuntimeError, match="1000 -> "):
        recommended.job(CHECK)
    for module in (COSTS, CATALOGUE):
        with pytest.raises(RuntimeError, match="didn't pass the check plan_counts"):
            recommended.job(module)
    assert gold_versions() == before

    # The next night silver is built again, and this time the check passes.
    execute(settings.ops_db(), "DELETE FROM ops.data_check WHERE details -> 'counts' ->> 'AZ 2027' = '1000'")
    assert recommended.plans() > 0
    names = recommended.lake("SELECT plan_name n FROM lakehouse.gold.medical_plans WHERE plan_year = 2027")
    assert "Renamed in November" in {r.n for r in names}


def test_a_person_can_accept_that_an_insurer_stops_with_half_of_its_plans(recommended):
    half = lines_of("plans")[::2]
    refused_delivery(
        recommended, "2026-11-25", "12 of 24 plans (50.0%) disappeared", plans=as_csv("plans", half)
    )

    deliver("2026-11-26", plans=as_csv("plans", half))
    accept_loss("2026-11-26", "AZ", 2027, "Robin Smith", ["12 of 24 plans"])
    recommended.plans()
    on_sale = recommended.lake(
        "SELECT count(*) n FROM lakehouse.gold.medical_plans WHERE state_code = 'AZ' AND plan_year = 2027 AND is_available"
    )
    assert on_sale[0].n == len(half)
    assert accepted_loss("2026-11-26", "AZ", 2027) is None, "it counts once"
    [(who,)] = recommended.ask_log(
        """SELECT details -> 'accepted' -> 'AZ 2027' ->> 'by' FROM ops.data_check
           WHERE check_name = 'plan_counts' ORDER BY id DESC LIMIT 1"""
    )
    assert who == "Robin Smith"

    recommended.recommendations()
    gone = recommended.lake(
        """SELECT count(*) n FROM lakehouse.gold.plan_recommendations r
           JOIN lakehouse.gold.medical_plans m ON m.plan_id = r.plan_id AND m.plan_year = r.plan_year
           WHERE NOT r.is_frozen AND NOT m.is_available"""
    )
    assert gone[0].n == 0, "who still has to choose only gets plans that are for sale"


def content(platform, table: str) -> tuple:
    """How many rows, and a checksum over all columns, except when and by which run a row was written."""
    names = session("test").table(f"lakehouse.{table}").columns
    columns = ", ".join(n for n in names if not n.startswith("_") and n != "calculated_at")
    sql = f"SELECT count(*), sum(CAST(xxhash64({columns}) AS decimal(38, 0))) FROM lakehouse.{table}"
    return tuple(platform.lake(sql)[0])


def test_everything_can_be_built_again_from_bronze(recommended):
    """After a repair in our own code, or when somebody changed a table by hand."""
    spoil = {
        "silver.dim_plans": "UPDATE {} SET plan_marketing_name = 'Wrong'",
        "silver.plan_benefit_design": "DELETE FROM {} WHERE benefit_name = 'specialist'",
        "silver.plan_pricing_detailed": "UPDATE {} SET base_premium = 1, tobacco_premium = 1",
        "gold.expected_oop": "UPDATE {} SET medical_expenses = 0",
        "gold.medical_plans": "UPDATE {} SET plan_name = 'Wrong'",
        "gold.plan_benefits_standardized": "UPDATE {} SET coverage_score = 0",
        "gold.plan_pricing_zip": "UPDATE {} SET base_premium = 1, tobacco_premium = 1",
    }
    prices = """SELECT onboarding_period_id, rank, plan_id, monthly_premium_after_allowance, expected_yearly_cost
                FROM serving.plan_recommendations ORDER BY 1, 2"""
    right, lists = {table: content(recommended, table) for table in spoil}, recommended.ask_hr(prices)
    for table, statement in spoil.items():
        recommended.lake(statement.format(f"lakehouse.{table}"))
        assert content(recommended, table) != right[table], table
    assert recommended.plans() == 0, "the jobs only look for new deliveries"
    recommended.recommendations()
    assert recommended.ask_hr(prices) != lists, "whoever still has to choose sees wrong prices"

    note_announced("plan_feed", unannounced("plan_feed"))
    rebuild.forget()
    recommended.plans()
    assert {table: content(recommended, table) for table in spoil} == right
    told = {table.removeprefix("gold.") for table in spoil if table.startswith("gold.")}
    assert set(unannounced("plan_feed")) == told, "so dag_recommendations starts by itself"
    recommended.recommendations()
    assert recommended.ask_hr(prices) == lists


@pytest.mark.parametrize(
    ("job", "table", "made_with", "spoil"),
    [
        (CATALOGUE, "gold.plan_benefits_standardized", "coverage_score_settings", "coverage_score = 0"),
        (COSTS, "gold.expected_oop", "expected_oop_assumptions", "medical_expenses = 0"),
    ],
)
def test_a_changed_settings_file_calculates_everything_again(recommended, job, table, made_with, spoil):
    """Without a new delivery. Otherwise a new weight would only count from the next delivery on."""
    right = content(recommended, table)
    recommended.lake(f"UPDATE lakehouse.{table} SET {spoil}")
    assert recommended.job(job) == 0, "nothing is new"
    execute(
        settings.ops_db(),
        "UPDATE ops.platform_state SET value = 'the checksum of another file' WHERE name = %s",
        (made_with,),
    )
    assert recommended.job(job) > 0, "so dag_recommendations starts by itself"
    assert content(recommended, table) == right
    assert recommended.job(job) == 0, "once is enough"


def test_a_delivery_with_a_wrong_year_can_be_taken_back(recommended, monkeypatch):
    """It was loaded before the rule on dates existed. Since then every correction is older than the newest one."""
    gold = (
        "gold.medical_plans",
        "gold.plan_pricing_zip",
        "gold.plan_benefits_standardized",
        "gold.expected_oop",
    )
    right = {table: content(recommended, table) for table in gold}
    periods = """SELECT _valid_from, _valid_to, _is_active, count(*) FROM lakehouse.bronze.cdc_plans
                 GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"""
    versions = recommended.lake(periods)
    first, *others = lines_of("plans")[::2]  # the plans that are on sale since 26 November
    wrong, correction = ({**first, "display_name": name} for name in ("Wrong year", "Corrected"))
    names = "SELECT DISTINCT plan_name n FROM lakehouse.gold.medical_plans WHERE plan_year = 2027"
    try:
        deliver("2027-12-20", plans=as_csv("plans", [wrong, *others]))
        with monkeypatch.context() as earlier:
            earlier.setattr(job_bronze_plan_feed, "business_today", lambda: date(2027, 12, 20))
            recommended.plans()
        assert "Wrong year" in {r.n for r in recommended.lake(names)}

        folder = deliver("2026-12-22", plans=as_csv("plans", [correction, *others]))
        with pytest.raises(RuntimeError, match="older than the delivery of 2027-12-20") as stopped:
            recommended.job(BRONZE)
        file, day = str(stopped.value).split("spark-job ")[1].split(". What to do")[0].split()
        object_store.delete_prefix(folder)

        assert recommended.job(file.removesuffix(".py").replace("/", "."), day) > 0
        assert recommended.lake(periods) == versions
        recommended.plans()
        assert {table: content(recommended, table) for table in right} == right, "as if it had never come"
        assert object_store.list_files("plan_feed/2027-12-20/") == []
        assert len(object_store.list_files("refused/plan_feed/2027-12-20/")) == len(FILES)

        deliver("2026-12-22", plans=as_csv("plans", [correction, *others]))
        recommended.plans()
        assert "Corrected" in {r.n for r in recommended.lake(names)}
        recommended.recommendations()
    finally:
        object_store.delete_prefix("refused/")


def test_the_list_of_a_removed_enrollment_goes_away(recommended):
    period = min(r[0] for r in published(recommended))
    recommended.hr(
        "UPDATE app.onboarding_period SET type = 'REPORTING', updated_at = now() WHERE id = %s", (period,)
    )
    recommended.capture(1)
    recommended.history()
    recommended.recommendations()
    assert period not in {r[0] for r in published(recommended)}


def test_an_old_as_of_never_replaces_a_frozen_list(recommended):
    """Playing the history again on a platform that is in use would put back what people saw long ago."""
    before = published(recommended)
    decided = {
        r.p
        for r in recommended.lake(
            "SELECT DISTINCT onboarding_period_id p FROM lakehouse.gold.plan_recommendations WHERE is_frozen"
        )
    }
    recommended.job("src.pipelines.recommendations.job_gold_plan_recommendations", "--as-of", "2025-11-01")
    recommended.recommendations()
    assert decided
    assert {r for r in published(recommended) if r[0] in decided} == {r for r in before if r[0] in decided}


def test_a_list_that_lost_most_of_its_rows_is_not_published(recommended):
    online = published(recommended)
    table = "lakehouse.gold.plan_recommendations"
    good = current_snapshot(session("test"), "gold.plan_recommendations")
    recommended.lake(f"DELETE FROM {table} WHERE rank > 1")
    with pytest.raises(RuntimeError, match="would shrink"):
        recommended.job(PUBLISH)
    assert published(recommended) == online, "the application keeps the last good lists"
    status, message = newest_run(recommended, "serving")
    year = int(message.split("plan year ")[1].split()[0])
    assert status == "failed"
    [reason] = losses.what_stopped(year)
    assert message.startswith(reason)
    assert losses.what_stopped(2099) == []

    recommended.lake(f"CALL lakehouse.system.rollback_to_snapshot('gold.plan_recommendations', {good})")
    assert recommended.job(PUBLISH) == 0, (
        "nothing of the refused lists went online, so nothing has to go back"
    )
    assert sorted(published(recommended)) == sorted(online)
