"""Pipeline 1 from the HR database to gold, including the days on which something goes wrong."""

from __future__ import annotations

import json

import pytest

from src.quality import job_compare_source
from src.sources.hr.capture import resync as resync_job
from src.sources.hr.capture import service
from src.sources.hr.capture.server import CAPTURED
from src.sources.hr.capture.service import RESYNC, SLOT, UNFINISHED, Capture, tables_without_old_rows
from src.sources.hr.tables import TABLES
from src.utils.run_log import get_state, set_state

pytestmark = pytest.mark.integration
END_OF_TIME = 9999


def somebody_not_insured(platform) -> str:
    """A family member without insurance, because the application doesn't delete the others."""
    return platform.ask_hr(
        """SELECT id FROM app.dependent d WHERE NOT EXISTS (SELECT 1 FROM app.insured i WHERE i.dependent_id = d.id)
           ORDER BY id LIMIT 1"""
    )[0][0]


def leave_of_absence(platform, number: int) -> str:
    """An employee who goes on leave. Returns the id of the new record."""
    person = platform.employee(number)
    platform.hr(
        """INSERT INTO app.leave_of_absence (start_date, end_date, employee_id, employer_id)
           SELECT '2026-12-01', '2027-02-28', id, employer_id FROM app.employee WHERE id = %s""",
        (person,),
    )
    return platform.ask_hr("SELECT id FROM app.leave_of_absence WHERE employee_id = %s", (person,))[0][0]


def lose_the_change_log(platform) -> None:
    platform.ask_hr("SELECT pg_drop_replication_slot(%s)", (SLOT,))


def test_the_loaded_history_equals_the_hr_database(platform):
    platform.compare()
    checks = dict(
        platform.ask_log(
            "SELECT table_name, checked_count FROM ops.data_check WHERE check_name = 'source_vs_gold'"
        )
    )
    assert set(checks) == set(TABLES)
    assert checks["employee"] == platform.ask_hr("SELECT count(*) FROM app.employee")[0][0]
    [(entries,)] = platform.ask_log(
        "SELECT checked_count FROM ops.data_check WHERE check_name = 'history_vs_app_log'"
    )
    assert entries > 0


@pytest.mark.parametrize("layer", ["bronze", "silver", "gold"])
def test_personal_numbers_are_codes_in_every_layer(platform, layer):
    for table, column in (("employee", "ssn"), ("employer", "tax_id")):
        [found] = platform.lake(
            f"SELECT count({column}) filled, count_if(length({column}) <> 64) readable FROM lakehouse.{layer}.{table}"
        )
        assert found.filled > 0
        assert found.readable == 0, f"{layer}.{table}.{column}"


def test_a_table_that_never_reached_gold_is_noticed(platform):
    """Gold doesn't have a table that is empty in the first load. In the small data set that is this one: only a company
    with 120 employees has a second kind of department."""
    assert platform.ask_hr("SELECT count(*) FROM app.sub_entity_2") == [(0,)]
    platform.hr(
        """INSERT INTO app.sub_entity_2 (name, employer_id)
           SELECT 'Night shift', id FROM app.employer ORDER BY id LIMIT 1"""
    )
    with pytest.raises(RuntimeError, match="1 records differ"):
        platform.compare()
    platform.capture(1)
    platform.compare()  # its file is waiting, so it isn't an error any more
    platform.history()
    platform.compare()


def test_running_again_changes_nothing(platform):
    assert platform.history() == 0


def test_a_change_becomes_a_new_version_and_closes_the_old_one(platform):
    person = platform.employee(0)
    before = platform.versions("employee", person)
    platform.hr("UPDATE app.employee SET last_name = 'Newname', updated_at = now() WHERE id = %s", (person,))
    assert platform.capture(1) == 1
    platform.history()

    *old, last_before, newest = platform.versions("employee", person)
    assert len(old) + 1 == len(before)
    assert (newest.last_name, newest._is_active, newest._valid_to.year) == ("Newname", True, END_OF_TIME)
    assert (last_before.last_name, last_before._is_active) == (before[-1].last_name, False)
    assert last_before._valid_to == newest._valid_from
    [now] = platform.lake(f"SELECT last_name FROM lakehouse.gold.employee WHERE id = '{person}'")
    assert now.last_name == "Newname"
    platform.compare()


def test_saving_without_changing_anything_makes_no_version(platform):
    person = platform.employee(1)
    before = platform.versions("employee", person)
    platform.hr("UPDATE app.employee SET updated_at = now() WHERE id = %s", (person,))
    platform.capture(1)
    platform.history()
    assert len(platform.versions("employee", person)) == len(before)


def test_a_deleted_record_leaves_gold_but_stays_in_the_history(platform):
    dependent = somebody_not_insured(platform)
    platform.hr("DELETE FROM app.dependent WHERE id = %s", (dependent,))
    platform.capture(1)
    platform.history()
    last = platform.versions("dependent", dependent)[-1]
    assert (last._is_deleted, last._is_active) == (True, False)
    assert platform.lake(f"SELECT 1 FROM lakehouse.gold.dependent WHERE id = '{dependent}'") == []
    platform.compare()


def test_a_changed_key_ends_the_old_record_and_starts_a_new_one(platform):
    """The key of a chosen doctor is the doctor's number, and the application can correct it."""
    [(period,)] = platform.ask_hr("SELECT id FROM app.onboarding_period ORDER BY id LIMIT 1")
    platform.hr(
        """INSERT INTO app.provider_preference (npi, name, onboarding_period_id, employee_id, employer_id)
           SELECT 1999999901, 'Dr. Example', id, employee_id, employer_id FROM app.onboarding_period WHERE id = %s""",
        (period,),
    )
    platform.capture(1)
    platform.history()
    platform.hr("UPDATE app.provider_preference SET npi = 1999999902 WHERE npi = 1999999901")
    assert platform.capture(2) == 2, "a delete and an insert"
    platform.history()
    doctors = "SELECT npi FROM lakehouse.gold.provider_preference WHERE npi BETWEEN 1999999901 AND 1999999902"
    assert [r.npi for r in platform.lake(doctors)] == [1999999902]
    [old] = platform.lake(
        "SELECT _is_deleted d FROM lakehouse.silver.provider_preference WHERE npi = 1999999901"
    )
    assert old.d
    platform.compare()


def test_a_value_that_fits_in_no_file_stops_nothing_and_stays_visible(platform, monkeypatch):
    monkeypatch.setattr(
        job_compare_source, "wait_for_capture", lambda *_: False
    )  # capture isn't running here
    [(period, before)] = platform.ask_hr(
        "SELECT id, waived_at FROM app.onboarding_period ORDER BY id LIMIT 1"
    )
    change = "UPDATE app.onboarding_period SET waived_at = %s WHERE id = %s"
    platform.hr(change, ("infinity", period))
    assert platform.capture(1) == 1
    [(reason, example)] = platform.ask_log(
        "SELECT reason, example FROM ops.rejected_rows WHERE table_name = 'onboarding_period'"
    )
    assert "waived_at" in reason
    assert period in example
    platform.history()
    with pytest.raises(RuntimeError, match="1 records differ"):
        platform.compare()
    platform.hr(change, (before, period))
    platform.capture(1)
    platform.history()
    platform.compare()


def test_a_crash_right_after_storing_a_file_loses_and_doubles_nothing(platform, monkeypatch):
    person = platform.employee(2)
    before = platform.versions("employee", person)
    platform.hr("UPDATE app.employee SET last_name = 'Crash', updated_at = now() WHERE id = %s", (person,))

    crashing = Capture(flush_seconds=0.2)

    def power_cut(*_: object) -> None:
        if crashing.events_total:
            raise RuntimeError("power cut")

    monkeypatch.setattr(crashing, "_confirm", power_cut)
    with pytest.raises(RuntimeError, match="power cut"):
        platform.capture(1, crashing)

    assert platform.capture(1) == 1, "Postgres sends the change again, because it was never confirmed"
    platform.history()
    stored = platform.lake(
        f"SELECT count(*) n, count(DISTINCT dms_change_seq) changes FROM lakehouse.bronze.employee "
        f"WHERE id = '{person}' AND last_name = 'Crash'"
    )
    assert (stored[0].n, stored[0].changes) == (2, 1), "bronze keeps both files"
    assert len(platform.versions("employee", person)) == len(before) + 1, "silver sees one change"
    platform.compare()


def test_a_new_column_in_the_application_reaches_gold(platform):
    person, other = platform.employee(3), platform.employee(4)
    before = len(platform.versions("employee", other))
    platform.hr("ALTER TABLE app.employee ADD COLUMN preferred_language text")
    platform.hr("UPDATE app.employee SET preferred_language = 'es' WHERE id = %s", (person,))
    platform.capture(1)
    platform.history()
    rows = platform.lake(
        f"SELECT id, preferred_language l FROM lakehouse.gold.employee WHERE id IN ('{person}', '{other}')"
    )
    assert {r.id: r.l for r in rows} == {person: "es", other: None}
    assert len(platform.versions("employee", other)) == before, "a new empty column is not a change"
    platform.compare()


def test_a_personal_number_in_a_new_column_is_a_code_and_a_person_hears_of_the_column(platform):
    """Nobody told us about these columns. One has a name that says it all, of the other only the values do."""
    person = platform.employee(4)
    platform.hr("ALTER TABLE app.employee ADD COLUMN spouse_ssn text, ADD COLUMN reference text")
    platform.hr(
        "UPDATE app.employee SET spouse_ssn = '666-12-3456', reference = '666123456' WHERE id = %s", (person,)
    )
    platform.capture(1)
    platform.history()
    for layer in ("bronze", "silver", "gold"):
        stored = platform.lake(
            f"SELECT spouse_ssn s, reference r FROM lakehouse.{layer}.employee WHERE spouse_ssn IS NOT NULL"
        )
        assert len(stored) == 1, layer
        assert len(stored[0].s) == 64, layer
        assert stored[0].r == stored[0].s, "the same number has the same code"
    platform.compare()
    [(passed, details)] = platform.ask_log(
        """SELECT passed, details FROM ops.data_check WHERE check_name = 'known_columns' AND table_name = 'employee'
           ORDER BY id DESC LIMIT 1"""
    )
    assert not passed
    assert {"spouse_ssn", "reference"} <= set(details["new"])
    assert sorted(details["coded"]) == ["reference", "spouse_ssn"]


def test_after_losing_the_change_log_a_resync_repairs_everything(platform):
    """Postgres threw away changes that capture had not read: among them a delete and an update."""
    person = platform.employee(5)
    dependent = somebody_not_insured(platform)
    lose_the_change_log(platform)
    platform.hr("DELETE FROM app.dependent WHERE id = %s", (dependent,))
    platform.hr("UPDATE app.employee SET last_name = 'Unseen', updated_at = now() WHERE id = %s", (person,))
    resync_job.resync()
    platform.history()
    assert platform.versions("dependent", dependent)[-1]._is_deleted
    assert platform.versions("employee", person)[-1].last_name == "Unseen"
    platform.compare()
    # And capture continues from the new starting point.
    platform.hr("UPDATE app.employee SET last_name = 'Seen', updated_at = now() WHERE id = %s", (person,))
    platform.capture(1)
    platform.history()
    platform.compare()


def test_a_resync_also_finds_a_record_that_only_waits_in_a_file(platform):
    """Its insert was captured, but not loaded yet. Its delete was lost."""
    leave = leave_of_absence(platform, 8)
    platform.capture(1)
    lose_the_change_log(platform)
    platform.hr("DELETE FROM app.leave_of_absence WHERE id = %s", (leave,))
    resync_job.resync()
    platform.history()
    assert platform.versions("leave_of_absence", leave)[-1]._is_deleted
    platform.compare()


def test_a_resync_repairs_a_truncate(platform):
    leave_of_absence(platform, 9)
    platform.capture(1)
    platform.history()
    count = "SELECT count(*) n FROM lakehouse.gold.leave_of_absence"
    assert platform.lake(count)[0].n > 0
    platform.hr("TRUNCATE app.leave_of_absence")
    resync_job.resync()
    platform.history()
    assert platform.lake(count)[0].n == 0
    platform.compare()


def test_a_resync_that_breaks_off_leaves_no_starting_point_and_can_be_repeated(platform, monkeypatch):
    copy_table = resync_job.copy_table

    def disk_full(cur, table, *others):
        if table == TABLES[1]:
            raise OSError("disk full")
        return copy_table(cur, table, *others)

    with monkeypatch.context() as m:
        m.setattr(resync_job, "copy_table", disk_full)
        with pytest.raises(OSError, match="disk full"):
            resync_job.resync()
    assert platform.ask_hr("SELECT 1 FROM pg_replication_slots WHERE slot_name = %s", (SLOT,)) == []
    assert get_state(RESYNC) == UNFINISHED

    person = platform.employee(5)
    platform.hr("UPDATE app.employee SET last_name = 'Between', updated_at = now() WHERE id = %s", (person,))
    platform.hr("ALTER TABLE app.leave_of_absence REPLICA IDENTITY DEFAULT")  # like a table that is new
    resync_job.resync()
    assert get_state(RESYNC) != UNFINISHED
    assert tables_without_old_rows() == [], "a resync also repairs that"
    platform.history()
    assert platform.versions("employee", person)[-1].last_name == "Between"
    platform.compare()


def test_changes_during_a_resync_are_neither_lost_nor_undone(platform, monkeypatch):
    """The application doesn't wait for us. Here it goes on right after the starting point, before the copy is made."""
    person, leaves, copy_tables = platform.employee(10), [], resync_job.copy_tables

    def meanwhile(*arguments):
        platform.hr(
            "UPDATE app.employee SET last_name = 'Meanwhile', updated_at = now() WHERE id = %s", (person,)
        )
        leaves.append(leave_of_absence(platform, 11))
        return copy_tables(*arguments)

    with monkeypatch.context() as m:
        m.setattr(resync_job, "copy_tables", meanwhile)
        resync_job.resync()
    platform.capture(2)
    platform.history()
    assert platform.versions("employee", person)[-1].last_name == "Meanwhile"
    assert platform.versions("leave_of_absence", leaves[0])[-1]._is_active
    platform.compare()


def test_after_a_move_to_another_server_the_new_values_win(platform, monkeypatch):
    """There is only one server here, so the old one is played: its log was far ahead, and it had another number."""
    person, position = platform.employee(12), service.lsn_to_int
    with monkeypatch.context() as m:
        m.setattr(service, "lsn_to_int", lambda lsn: position(lsn) + 10**12)
        platform.hr("UPDATE app.employee SET last_name = 'Old', updated_at = now() WHERE id = %s", (person,))
        leave = leave_of_absence(platform, 13)
        platform.capture(2)
    platform.history()
    set_state(CAPTURED, json.dumps(json.loads(get_state(CAPTURED)) | {"system": "1"}))

    platform.hr("UPDATE app.employee SET last_name = 'New', updated_at = now() WHERE id = %s", (person,))
    platform.hr("DELETE FROM app.leave_of_absence WHERE id = %s", (leave,))
    with pytest.raises(RuntimeError, match="another HR database"):
        platform.capture(1)
    resync_job.resync()
    platform.history()
    assert platform.versions("employee", person)[-1].last_name == "New"
    assert platform.versions("leave_of_absence", leave)[-1]._is_deleted
    platform.compare()

    platform.hr("UPDATE app.employee SET last_name = 'Newer', updated_at = now() WHERE id = %s", (person,))
    platform.capture(1)
    platform.history()
    assert platform.versions("employee", person)[-1].last_name == "Newer"
    platform.compare()


def test_a_rebuilt_history_is_checked_again(platform):
    count = "SELECT count(*) FROM ops.data_check WHERE check_name = 'scd2_valid' AND table_name = 'agency'"
    platform.job("src.quality.job_check_scd2")
    [(before,)] = platform.ask_log(count)
    platform.job("src.quality.job_check_scd2")
    assert platform.ask_log(count) == [(before,)], "nothing new, nothing to check"
    platform.job("src.sources.hr.job_silver_hr_scd2", "--rebuild", "agency")
    platform.job("src.quality.job_check_scd2")
    assert platform.ask_log(count) == [(before + 1,)]
    platform.job("src.quality.job_check_scd2", "--all")
    assert platform.ask_log(count) == [(before + 2,)]


@pytest.mark.parametrize("layer", ["gold", "silver"])
def test_a_damaged_row_is_found_and_repaired(platform, monkeypatch, layer):
    person = platform.employee(6)
    [right] = platform.lake(f"SELECT last_name FROM lakehouse.gold.employee WHERE id = '{person}'")
    platform.lake(f"UPDATE lakehouse.{layer}.employee SET last_name = 'Damaged' WHERE id = '{person}'")
    if layer == "silver":
        platform.job("src.sources.hr.job_gold_hr", "--rebuild", "employee")  # the damage reaches gold
    monkeypatch.setattr(
        job_compare_source, "wait_for_capture", lambda *_: False
    )  # capture isn't running here
    with pytest.raises(RuntimeError, match="1 records differ"):
        platform.compare()

    if layer == "silver":
        assert platform.job("src.sources.hr.job_silver_hr_scd2", "--rebuild", "employee") > 0
    assert platform.job("src.sources.hr.job_gold_hr", "--rebuild", "employee") == 1
    [repaired] = platform.lake(f"SELECT last_name FROM lakehouse.gold.employee WHERE id = '{person}'")
    assert repaired.last_name == right.last_name
    platform.compare()
