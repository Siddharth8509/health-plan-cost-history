"""The look at a vendor delivery before it is loaded, as a person uses it. The rules have their own tests."""

from __future__ import annotations

import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.sources.plan_feed import delivery as rules
from src.sources.plan_feed.schema import FILES
from src.utils import settings
from src.utils.object_store import StoredFile
from tests.sources.plan_feed.vendor_files import delivery
from tools import check_delivery as tool

MARCH, APRIL = "2026-03-01", "2026-04-01"


class Landing:
    """The landing zone and the run log in memory."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.loaded: dict[str, str] = {}
        self.state: dict[str, str] = {}

    def add(self, day: str, content: dict[str, bytes], loaded: bool = True, state: str = "AZ") -> None:
        paths = {f"plan_feed/{day}/2026/{state}/{name}.csv": body for name, body in content.items()}
        self.files |= paths
        if loaded:
            self.loaded |= {path: str(hash(body)) for path, body in paths.items()}

    def list_files(self, prefix: str) -> list[StoredFile]:
        return [
            StoredFile(k, str(hash(v)), len(v)) for k, v in sorted(self.files.items()) if k.startswith(prefix)
        ]

    def delete_object(self, Bucket: str, Key: str) -> None:
        del self.files[Key]


@pytest.fixture
def landing(monkeypatch: pytest.MonkeyPatch) -> Landing:
    zone = Landing()
    store = tool.object_store
    monkeypatch.setattr(store, "list_files", zone.list_files)
    monkeypatch.setattr(store, "get", lambda key: zone.files[key])
    monkeypatch.setattr(store, "put", lambda key, body: zone.files.update({key: body}))
    monkeypatch.setattr(store, "client", lambda: zone)
    monkeypatch.setattr(settings, "storage", lambda: SimpleNamespace(landing_bucket="landing"))
    monkeypatch.setattr(tool, "loaded_files", lambda: zone.loaded)
    monkeypatch.setattr(tool, "business_today", lambda: date(2026, 12, 22))
    monkeypatch.setattr(rules, "get_state", zone.state.get)
    monkeypatch.setattr(rules, "set_state", zone.state.__setitem__)
    return zone


def folder(root: Path, day: str, content: dict[str, bytes], place: str = "2026/AZ") -> str:
    target = root / day / place
    target.mkdir(parents=True, exist_ok=True)
    for name, body in content.items():
        (target / f"{name}.csv").write_bytes(body)
    return str(root / day)


def run(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> int:
    monkeypatch.setattr(sys, "argv", ["check_delivery", *arguments])
    return tool.main()


def test_the_tool_needs_no_spark() -> None:
    """It runs in the small image, which has none."""
    code = "import sys, tools.check_delivery; sys.exit('pyspark' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_a_good_delivery_is_stored_where_the_load_looks_for_it(landing, monkeypatch, tmp_path) -> None:
    assert run(monkeypatch, folder(tmp_path, MARCH, delivery())) == 0
    assert landing.files == {}, "looking changes nothing"
    assert run(monkeypatch, folder(tmp_path, MARCH, delivery()), "--upload") == 0
    assert set(landing.files) == {f"plan_feed/{MARCH}/2026/AZ/{name}.csv" for name in FILES}


def test_a_date_is_used_once(landing, monkeypatch, tmp_path) -> None:
    landing.add(MARCH, delivery())
    with pytest.raises(SystemExit, match="There already is a delivery of 2026-03-01"):
        run(monkeypatch, folder(tmp_path, MARCH, delivery()), "--upload")


@pytest.mark.parametrize("place", ["2026/Arizona", "26/AZ", "AZ/2026", "2026"])
def test_a_folder_that_the_load_would_stop_at_is_refused(landing, monkeypatch, tmp_path, place) -> None:
    with pytest.raises(SystemExit, match="is in the wrong place, and the load would stop at it"):
        run(monkeypatch, folder(tmp_path, MARCH, delivery(), place), "--upload")
    assert landing.files == {}


@pytest.mark.parametrize("day", ["march", "2026-3-1", "2026-02-31"])
def test_the_folder_is_named_after_the_day(landing, monkeypatch, tmp_path, day) -> None:
    with pytest.raises(SystemExit, match="must be named after the delivery date"):
        run(monkeypatch, folder(tmp_path, day, delivery()))


def test_a_delivery_older_than_the_last_one_is_refused(landing, monkeypatch, tmp_path, capsys) -> None:
    landing.add(APRIL, delivery())
    assert run(monkeypatch, folder(tmp_path, MARCH, delivery()), "--upload") == 1
    assert "older than the delivery of 2026-04-01" in capsys.readouterr().out
    assert run(monkeypatch, "--stored", APRIL) == 0


def test_a_wrong_year_is_noticed_before_the_files_are_stored(landing, monkeypatch, tmp_path, capsys) -> None:
    landing.add(MARCH, delivery())
    assert run(monkeypatch, folder(tmp_path, "2027-12-20", delivery()), "--upload") == 1
    assert "dated 2027-12-20, and today is 2026-12-22" in capsys.readouterr().out
    assert set(landing.files) == set(landing.loaded)


def test_a_stored_delivery_that_came_too_late_gets_the_same_answer_as_from_the_load(
    landing, monkeypatch, capsys
):
    landing.add(MARCH, delivery())
    landing.add("2026-02-01", delivery(), loaded=False)
    assert run(monkeypatch, "--stored", "2026-02-01") == 1
    assert f"older than the delivery of {MARCH}, which is already loaded" in capsys.readouterr().out


def test_a_wrong_year_that_was_loaded_has_to_be_taken_back(landing, monkeypatch, capsys) -> None:
    landing.add("2027-12-20", delivery())
    assert run(monkeypatch, "--stored", "2027-12-20") == 1
    assert "It was loaded, so take it back: " in capsys.readouterr().out


def test_a_loss_needs_a_name(landing, monkeypatch, tmp_path, capsys) -> None:
    landing.add(MARCH, delivery(10))
    smaller = folder(tmp_path, APRIL, delivery(6))
    assert run(monkeypatch, smaller, "--upload") == 1
    assert "loss     plans: 4 of 10 plans (40.0%) disappeared" in capsys.readouterr().out
    assert not any(APRIL in path for path in landing.files)

    assert run(monkeypatch, smaller, "--upload", "--accept-loss-by", "Robin Smith") == 0
    assert "accepted by Robin Smith" in capsys.readouterr().out
    assert sum(APRIL in path for path in landing.files) == len(FILES)
    accepted = rules.accepted_loss(date.fromisoformat(APRIL), "AZ", 2026)
    assert accepted is not None
    assert accepted["by"] == "Robin Smith"


def test_a_name_does_not_help_against_a_block(landing, monkeypatch, tmp_path) -> None:
    files = delivery()
    del files["counties"]
    with pytest.raises(SystemExit, match="Only a loss can be accepted"):
        run(monkeypatch, folder(tmp_path, MARCH, files), "--upload", "--accept-loss-by", "Robin Smith")
    assert (landing.files, landing.state) == ({}, {})


def test_a_refused_delivery_can_be_moved_out_of_the_way(landing, monkeypatch) -> None:
    landing.add(MARCH, delivery())
    landing.add(APRIL, delivery(1), loaded=False)
    assert run(monkeypatch, "--set-aside", APRIL) == 0
    assert {k.split("/")[1] for k in landing.files if k.startswith("plan_feed/")} == {MARCH}
    assert sum(k.startswith(f"refused/plan_feed/{APRIL}/") for k in landing.files) == len(FILES)


def test_only_the_file_that_was_replaced_afterwards_is_moved(landing, monkeypatch) -> None:
    landing.add(MARCH, delivery())
    replaced = f"plan_feed/{MARCH}/2026/AZ/plans.csv"
    landing.files[replaced] = b"something else"
    assert run(monkeypatch, "--set-aside", MARCH) == 0
    assert landing.files[f"refused/{replaced}"] == b"something else"
    assert sum(k.startswith("plan_feed/") for k in landing.files) == len(FILES) - 1


NOTES = f"plan_feed/{MARCH}/2026/AZ/notes.txt"
DENTAL = f"plan_feed/{MARCH}/2026/AZ/dental_plans.csv"


def moved(landing: Landing) -> set[str]:
    return {k.removeprefix("refused/") for k in landing.files if k.startswith("refused/")}


@pytest.mark.parametrize("path", [NOTES, DENTAL, f"plan_feed/{APRIL}/plans.csv", "plan_feed/plans (1).csv"])
def test_a_file_in_the_wrong_place_can_be_moved_by_its_path(landing, monkeypatch, path) -> None:
    landing.add(MARCH, delivery())
    landing.files[path] = b"what is this?"
    assert run(monkeypatch, "--set-aside", path) == 0
    assert moved(landing) == {path}
    assert landing.files[f"refused/{path}"] == b"what is this?"
    assert run(monkeypatch, "--stored", MARCH) == 0, "and the load can go on"


def test_a_folder_in_the_wrong_place_goes_with_one_command(landing, monkeypatch) -> None:
    landing.add(MARCH, delivery())
    landing.add(APRIL, delivery(), loaded=False, state="Arizona")
    landing.add(APRIL, delivery(), loaded=False)
    assert run(monkeypatch, "--set-aside", f"plan_feed/{APRIL}/2026/Arizona") == 0
    assert moved(landing) == {f"plan_feed/{APRIL}/2026/Arizona/{name}.csv" for name in FILES}


def test_only_that_file_goes_and_not_those_whose_names_start_the_same(landing, monkeypatch) -> None:
    landing.add(MARCH, delivery())
    path = f"plan_feed/{MARCH}/2026/AZ/plan"  # plans.csv and plan_counties.csv lie next to it
    landing.files[path] = b""
    assert run(monkeypatch, "--set-aside", path) == 0
    assert moved(landing) == {path}
    assert set(landing.loaded) <= set(landing.files)


def test_a_refused_day_goes_with_everything_that_lies_in_it(landing, monkeypatch) -> None:
    """Also when a file of another day is in the wrong place: one problem at a time."""
    landing.add(MARCH, delivery())
    landing.files[DENTAL] = b"id"
    landing.add(APRIL, delivery(1), loaded=False)
    wrong = f"plan_feed/{APRIL}/read me.txt"
    landing.files[wrong] = b"hello"
    assert run(monkeypatch, "--set-aside", APRIL) == 0
    assert moved(landing) == {wrong, *(f"plan_feed/{APRIL}/2026/AZ/{name}.csv" for name in FILES)}
    assert run(monkeypatch, "--set-aside", MARCH) == 0
    assert DENTAL in moved(landing)
    assert set(landing.loaded) <= set(landing.files), "what was loaded stays"


@pytest.mark.parametrize(
    "path", [f"plan_feed/{MARCH}/2026/AZ/plans.csv", f"plan_feed/{MARCH}", "plan_feed/no.csv"]
)
def test_a_path_never_takes_a_file_that_is_in_its_place(landing, monkeypatch, path) -> None:
    """One file less makes a complete delivery incomplete."""
    landing.add(MARCH, delivery(), loaded=False)
    with pytest.raises(SystemExit, match="Nothing was moved"):
        run(monkeypatch, "--set-aside", path)
    assert not moved(landing)


def test_a_date_that_is_refused_twice_keeps_both_deliveries(landing, monkeypatch) -> None:
    for content in (b"first", b"second"):
        landing.files[NOTES] = content
        assert run(monkeypatch, "--set-aside", MARCH) == 0
    assert set(landing.files.values()) == {b"first", b"second"}


def test_nothing_is_moved_from_a_day_that_was_loaded(landing, monkeypatch) -> None:
    landing.add(MARCH, {**delivery(), "a_name_we_knew": b"id"})
    with pytest.raises(SystemExit, match="Nothing was moved"):
        run(monkeypatch, "--set-aside", MARCH)
    assert not moved(landing)


@pytest.mark.parametrize("arguments", [("--stored", APRIL), ()])
def test_a_look_says_how_to_solve_a_file_in_the_wrong_place(
    landing, monkeypatch, tmp_path, arguments
) -> None:
    """The load would stop at it, so a delivery next to it isn't fine either."""
    landing.add(MARCH, delivery())
    landing.files[NOTES] = b"hello"
    with pytest.raises(SystemExit, match=r"Unexpected file .*notes\.txt.* --set-aside"):
        run(monkeypatch, *(arguments or (folder(tmp_path, APRIL, delivery()),)))


@pytest.mark.parametrize("what", ["yesterday", "2026-02-31", "refused/plan_feed/x.csv"])
def test_what_to_set_aside_is_a_day_or_a_path(landing, monkeypatch, what) -> None:
    with pytest.raises(SystemExit, match="a delivery date or a path that starts with plan_feed/"):
        run(monkeypatch, "--set-aside", what)


def test_a_file_that_was_replaced_after_the_load_is_noticed(landing, monkeypatch, capsys) -> None:
    landing.add(MARCH, delivery())
    assert run(monkeypatch, "--stored", MARCH) == 0
    path = f"plan_feed/{MARCH}/2026/AZ/plans.csv"
    landing.files[path] += b"\n"  # the content is still fine, but it isn't what we loaded
    assert run(monkeypatch, "--stored", MARCH) == 1
    assert "plans.csv was loaded before, and now has other content" in capsys.readouterr().out


def test_a_half_loaded_delivery_is_finished_and_not_moved(landing, monkeypatch) -> None:
    landing.add(MARCH, delivery())
    for path in list(landing.loaded)[:3]:
        del landing.loaded[path]
    with pytest.raises(SystemExit, match="loaded for a part"):
        run(monkeypatch, "--set-aside", MARCH)
    assert len(landing.files) == len(FILES)
