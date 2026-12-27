"""The numbers of the coverage score, read from score.csv.

A plan is lean when it has a high deductible, high copays or a narrow network. The file says how much each of them matters,
compared with the average plan of the same state and year.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from pathlib import Path

SCORE_FILE = Path(__file__).with_name("score.csv")
NETWORKS = ("PPO", "POS", "EPO", "HMO")
COPAYS = ("pcp", "specialist", "rx1", "rx2", "rx3")
PROPERTIES = ("network", "deductible", "max_out_of_pocket", *COPAYS)
SETTINGS = {"network": NETWORKS, "weight": PROPERTIES, "full_price": COPAYS}
LOWEST = {"network": -math.inf, "weight": 0, "full_price": 0.01}


@dataclass(frozen=True)
class Score:
    networks: dict[str, float]  # a high number is a lean plan
    weights: dict[str, float]
    full_prices: dict[str, float]  # what a visit costs when the plan has no copay from day one


def number(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        raise ValueError(f"score.csv: {text!r} is no number") from None


def read_score(path: Path = SCORE_FILE) -> Score:
    found: dict[str, dict[str, float]] = {setting: {} for setting in SETTINGS}
    with path.open(encoding="utf-8") as f:
        for line in csv.DictReader(f):
            setting, name = line["setting"], line["name"]
            if setting not in SETTINGS:
                raise ValueError(f"score.csv: {setting!r} is none of {', '.join(SETTINGS)}")
            if name in found[setting]:
                raise ValueError(f"score.csv: {setting} of {name} is there twice")
            found[setting][name] = number(line["value"])
    for setting, names in SETTINGS.items():
        if missing := [name for name in names if name not in found[setting]]:
            raise ValueError(f"score.csv: {setting}: {', '.join(missing)} is missing")
        # A new kind of network may be added to the file. The other names are columns that the job makes.
        unknown = sorted(found[setting].keys() - set(names))
        if unknown and setting != "network":
            raise ValueError(f"score.csv: {setting}: nothing is called {', '.join(unknown)}")
        for name, value in found[setting].items():
            if not math.isfinite(value) or value < LOWEST[setting]:
                raise ValueError(f"score.csv: {setting} of {name} can't be {value}")
    # Always in the same order, so that the score is the same to the last digit, however the file is sorted
    ordered = ({name: found[setting][name] for name in names} for setting, names in SETTINGS.items())
    networks, weights, full_prices = ordered
    return Score(networks | found["network"], weights, full_prices)
