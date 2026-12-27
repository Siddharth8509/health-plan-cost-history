"""score.csv: the numbers of the coverage score. A typing mistake must not change every ranking in silence."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.pipelines.plan_catalogue.score import COPAYS, PROPERTIES, SCORE_FILE, read_score


def with_line(tmp_path: Path, old: str, new: str) -> Path:
    text = SCORE_FILE.read_text(encoding="utf-8")
    assert text.count(old) == 1
    changed = tmp_path / "score.csv"
    changed.write_text(text.replace(old, new), encoding="utf-8")
    return changed


def test_our_own_file_is_complete():
    score = read_score()
    assert tuple(score.weights) == PROPERTIES, (
        "always in this order: the sum is then the same to the last digit"
    )
    assert tuple(score.full_prices) == COPAYS
    assert score.networks["PPO"] < score.networks["HMO"], "a high number is a lean plan"
    assert max(score.weights, key=score.weights.__getitem__) == "deductible"


def test_a_changed_number_is_used(tmp_path):
    score = read_score(with_line(tmp_path, "weight,deductible,4,", "weight,deductible,1.5,"))
    assert score.weights["deductible"] == 1.5


def test_a_new_kind_of_network_can_be_added(tmp_path):
    score = read_score(with_line(tmp_path, "network,HMO,1,", "network,HMO,1,narrow\nnetwork,INDEMNITY,-2,"))
    assert score.networks["INDEMNITY"] == -2


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("weight,deductible,4,", "weight,deductable,4,", "weight: deductible is missing"),
        ("weight,deductible,4,", "weight,deductible,-4,", "weight of deductible"),
        ("weight,deductible,4,", "weight,deductible,four,", "'four' is no number"),
        ("weight,deductible,4,", "weight,deductible,nan,", "weight of deductible"),
        ("weight,deductible,4,", "weight,network,4,", "weight of network is there twice"),
        ("weight,deductible,4,", "wait,deductible,4,", "'wait'"),
        ("full_price,pcp,200,", "full_price,pcp,0,", "full_price of pcp"),
        ("full_price,pcp,200,", "full_price,gp,200,", "full_price: pcp is missing"),
        (
            "full_price,pcp,200,",
            "full_price,pcp,200,\nfull_price,gp,200,",
            "full_price: nothing is called gp",
        ),
        ("network,HMO,1,", "network,HM0,1,", "network: HMO is missing"),
    ],
)
def test_a_typing_mistake_stops_the_job(tmp_path, old, new, problem):
    with pytest.raises(ValueError, match=r"^score\.csv: ") as stopped:
        read_score(with_line(tmp_path, old, new))
    assert problem in str(stopped.value)
