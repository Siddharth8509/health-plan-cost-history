"""What Docker hears when it asks whether the capture service works (docker/tools/capture_health.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

FILE = Path(__file__).parents[3] / "docker/tools/capture_health.py"


@pytest.fixture
def ask(monkeypatch: pytest.MonkeyPatch) -> Any:
    spec = importlib.util.spec_from_file_location("capture_health", FILE)
    health = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(health)
    monkeypatch.setattr(health.settings, "ops_db", lambda: "run log")
    monkeypatch.setattr(health.settings, "source_db", lambda: "HR database")

    def ask(seconds_since_last_sign: float | None, has_starting_point: bool) -> str | None:
        answers = {
            "run log": [(seconds_since_last_sign,)],
            "HR database": [(1,)] if has_starting_point else [],
        }
        monkeypatch.setattr(health, "query", lambda database, sql: answers[database])
        return health.complaint()

    return ask


def test_a_service_that_gave_a_sign_of_life_works(ask):
    assert ask(12.5, True) is None


@pytest.mark.parametrize("last_sign", [600.0, None])
def test_a_service_that_should_read_but_gives_no_sign_does_not_work(ask, last_sign):
    assert "no sign of life" in ask(last_sign, True)


@pytest.mark.parametrize("last_sign", [600.0, None])
def test_waiting_for_a_starting_point_is_no_reason_to_hold_up_the_platform(ask, last_sign):
    """Before the first load, and after a restore. A resync makes the starting point, and for that the platform has to run."""
    assert ask(last_sign, False) is None
