"""The two guards that keep a half-empty result away from the application and from everything after it."""

import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from src.pipelines.recommendations import job_publish_recommendations as job
from src.pipelines.recommendations import losses
from src.pipelines.recommendations.job_publish_recommendations import refusals
from src.quality.job_check_plan_counts import shrunk
from src.sources.plan_feed import delivery


def test_a_normal_result_is_published():
    assert refusals({2026: 100, 2027: 50}, {2026: 100, 2027: 40}) == []
    assert refusals({}, {2026: 5}) == [], "the first time there is nothing to compare with"


def test_an_empty_a_missing_and_a_shrunken_year_are_refused():
    assert refusals({}, {}) == ["there is nothing to publish"]
    assert refusals({2026: 100, 2027: 50}, {2026: 100}) == ["plan year 2027 is missing (50 rows are online)"]
    assert refusals({2026: 100}, {2026: 69}) == ["plan year 2026 would shrink from 100 to 69 rows"]


def test_a_year_with_a_handful_of_people_may_disappear():
    """The first person for a new year may leave again. That is 100% of the year, and no reason to stop all others."""
    assert refusals({2027: 500, 2028: 5}, {2027: 500}) == []
    assert refusals({2028: 49}, {2028: 5}) == []
    assert refusals({2028: 50}, {2028: 5}) == ["plan year 2028 would shrink from 50 to 5 rows"], "ten people"


def test_an_accepted_year_may_shrink_and_no_other_one():
    online, new = {2026: 100, 2027: 100}, {2027: 10}
    assert refusals(online, new, accepted={2026: 0}) == ["plan year 2027 would shrink from 100 to 10 rows"]
    assert refusals(online, new, accepted={2026: 0, 2027: 0.05}) == []
    assert refusals({2026: 100}, {}, accepted={2026: 0}) == ["there is nothing to publish"], (
        "never by anybody"
    )


def test_a_yes_to_a_loss_is_no_yes_to_a_larger_one():
    accepted = {2027: 0.5}
    assert refusals({2027: 100}, {2027: 50}, accepted) == []
    assert refusals({2026: 5, 2027: 100}, {2026: 5, 2027: 49}, accepted) == [
        "plan year 2027 would shrink from 100 to 49 rows"
    ]


@pytest.mark.parametrize(
    ("message", "left"),
    [
        ("plan year 2027: 9 of 9 enrollments with a list are gone; plan year 2028: 4 of 10 enrollments with a list are gone. Is", 0.6),
        ("Not published: plan year 2027 is missing (50 rows are online); plan year 2028 would shrink from 200 to 90 rows. ", 0.45),
        ("Not published: plan year 2027 would shrink from 100 to 60 rows; plan year 2028 is missing (60 rows are online). ", 0),
    ],
)  # fmt: skip
def test_how_much_was_left_when_a_job_stopped(message, left):
    assert losses.share_left(message, 2028) == pytest.approx(left)


@pytest.fixture
def state(monkeypatch) -> dict[str, str]:
    """ops.platform_state as a dictionary."""
    kept: dict[str, str] = {}
    monkeypatch.setattr(delivery, "set_state", kept.__setitem__)
    monkeypatch.setattr(delivery, "get_state", kept.get)
    monkeypatch.setattr(losses.settings, "ops_db", lambda: None)
    return kept


def test_a_person_accepts_the_loss_that_stopped_a_job(monkeypatch, state, capsys):
    stopped = f"Not published: plan year 2028 is missing (60 rows are online). {losses.HOW_TO_ACCEPT}"

    def query(_db: None, sql: str, params: tuple) -> list[tuple]:
        if "platform_state" in sql:
            return [(name,) for name in state if name.startswith(params[0])]
        return [(stopped,)] if "2028" in params[1] else []

    monkeypatch.setattr(losses, "query", query)

    def accept(year: str, name: str) -> None:
        monkeypatch.setattr(sys, "argv", ["losses", "--plan-year", year, "--accept-loss-by", name])
        losses.main()

    with pytest.raises(SystemExit, match="No job has stopped because of plan year 2027"):
        accept("2027", "Robin Smith")
    with pytest.raises(SystemExit):
        accept("2028", "  ")
    assert losses.accepted_shares([2026, 2027, 2028]) == {}

    accept("2028", "Robin Smith")
    assert "Robin Smith accepts" in capsys.readouterr().out
    assert losses.accepted_shares([2026, 2027, 2028]) == {2028: 0}

    delivery.accept_loss("2026-11-26", "AZ", 2028, "Robin Smith", ["12 of 24 plans"])
    losses.use_acceptances()
    assert losses.accepted_shares([2026, 2027, 2028]) == {}, "it counts once"
    assert delivery.accepted_loss("2026-11-26", "AZ", 2028), "that is about a delivery, not about our lists"
    [name, _] = state
    kept = state[name]
    assert name == "accepted_loss recommended lists all states 2028"
    assert "Robin Smith" in kept, "who said so stays on record"
    assert "60 rows are online" in kept, "and what was lost"
    assert "docker compose" not in kept


@pytest.mark.parametrize(("behind", "used"), [([], True), (["medical_plans"], False)])
def test_a_yes_is_over_when_a_run_finds_nothing_lost(monkeypatch, behind, used):
    """Unless the ranking didn't look, because it waits for a delivery: then the loss may still be there."""
    asked = []
    monkeypatch.setattr(job, "job_run", lambda *_: nullcontext(SimpleNamespace(skipped=False)))
    monkeypatch.setattr(job.spark_utils, "current_snapshot", lambda *_: 7)
    monkeypatch.setattr(job, "get_watermark", lambda *_: 7)
    monkeypatch.setattr(job, "gold_behind", lambda: behind)
    monkeypatch.setattr(job, "use_acceptances", lambda: asked.append(True))
    assert job.run(None) == 0
    assert bool(asked) == used


def test_plan_counts_may_shrink_a_little_but_not_a_lot():
    before = {"AZ 2026": 150, "TX 2026": 200}
    assert shrunk(before, {"AZ 2026": 146, "TX 2026": 200, "AZ 2027": 150}) == {}
    assert shrunk(before, {"AZ 2026": 12}) == {"AZ 2026": "150 -> 12", "TX 2026": "200 -> 0"}
