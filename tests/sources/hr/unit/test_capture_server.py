"""After a restore or a move, the HR database counts its log from a lower position again. What was stored before must
not win from what happens now, and capture must never read on from another server by itself. No database needed."""

import json

import pytest

from src.sources.hr.capture import server
from src.sources.hr.capture.files import change_seq, place
from src.sources.hr.capture.server import CAPTURED, Server, generation_to_go_on, next_generation, server_of

OLD = Server("7390000000000000001", 1, 239_057_184)
NEW = Server("7400000000000000002", 1, 26_000_000)


@pytest.fixture
def state(monkeypatch):
    """The platform's notes."""
    found = {}
    monkeypatch.setattr(server, "get_state", found.get)
    monkeypatch.setattr(server, "set_state", found.__setitem__)
    return found


# ---------------------------------------------------------------------- the order of changes
def test_a_change_on_a_new_server_comes_after_everything_on_the_old_one():
    old, new = place(0, OLD.position), place(1, NEW.position)
    assert change_seq(old, 9_999_999_999) < change_seq(new, 1)
    assert change_seq(new, 2) < change_seq(place(1, NEW.position + 1), 1)
    assert len(change_seq(new, 1)) == 30


def test_the_numbers_from_before_generations_existed_stay_as_they_are():
    assert change_seq(place(0, 239_057_184), 3) == "000000000002390571840000000003"


@pytest.mark.parametrize(("generation", "position"), [(10_000, 1), (0, 10**16), (-1, 1)])
def test_a_place_that_does_not_fit_is_refused_and_never_mixed_up_with_another(generation, position):
    with pytest.raises(ValueError, match="generation"):
        place(generation, position)


# ---------------------------------------------------------------------- which server it is
def test_postgres_says_itself_which_server_it_is():
    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def execute(self, command):
            assert command == "IDENTIFY_SYSTEM"

        def fetchone(self):
            return OLD.system, 1, "0/E3FB760", None

    class Replication:
        cursor = Cursor

    assert server_of(Replication()) == Server(OLD.system, 1, 0xE3FB760)


def test_the_first_server_is_remembered(state):
    assert generation_to_go_on(OLD, confirmed=0) == 0
    assert json.loads(state[CAPTURED]) == {"generation": 0, "system": OLD.system, "timeline": 1}


def test_capture_goes_on_with_the_server_it_knows(state):
    generation_to_go_on(OLD, confirmed=0)
    before = dict(state)
    assert generation_to_go_on(OLD, confirmed=OLD.position) == 0
    assert state == before


@pytest.mark.parametrize(
    "other",
    [NEW, Server(NEW.system, 1, OLD.position + 1), Server(OLD.system, 2, OLD.position + 1)],
    ids=["another server", "another server whose log is further", "a standby took over"],
)
def test_capture_refuses_another_server_and_says_what_to_do(state, other):
    generation_to_go_on(OLD, confirmed=0)
    before = dict(state)
    with pytest.raises(RuntimeError, match=r"another HR database.*run\.cmd resync"):
        generation_to_go_on(other, confirmed=0)
    assert state == before, "the next start has to refuse as well"


@pytest.mark.parametrize("remembered", [True, False])
def test_capture_refuses_a_server_that_was_put_back_to_an_earlier_moment(state, remembered):
    """A disk that was restored has the same number and the same timeline. Only its log is shorter than what we read."""
    if remembered:
        generation_to_go_on(OLD, confirmed=0)
    before = dict(state)
    with pytest.raises(RuntimeError, match=r"earlier moment.*run\.cmd resync"):
        generation_to_go_on(Server(OLD.system, 1, OLD.position - 1), confirmed=OLD.position)
    assert state == before


def test_every_full_copy_starts_a_new_generation_and_capture_goes_on_in_it(state):
    generation_to_go_on(OLD, confirmed=0)
    assert next_generation(NEW) == 1
    assert generation_to_go_on(NEW, confirmed=0) == 1
    assert next_generation(NEW) == 2, (
        "also on the same server: nobody has to find out whether it was put back"
    )


def test_a_platform_from_before_this_note_existed_can_be_repaired_too(state):
    assert next_generation(NEW) == 1
