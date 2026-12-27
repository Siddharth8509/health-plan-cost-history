"""Real ZIP codes, counties and populations, from public files.

ZIP and county pairs: US Census Bureau, 2020 ZCTA to county relationship file (public domain).
County population: US Census Bureau, county population estimates 2024 (public domain).
Place names and coordinates: GeoNames, https://www.geonames.org (CC BY 4.0).

Rating areas are the regions in which an insurer charges one price. Their number per state is real; which
county belongs to which is approximated by grouping neighbouring counties.
"""

from __future__ import annotations

import io
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from tools.data_generator.settings import Random

SOURCES = {
    "zcta_county.txt": "https://www2.census.gov/geo/docs/maps-data/data/rel2020/zcta520/tab20_zcta520_county20_natl.txt",
    "county_population.csv": "https://www2.census.gov/programs-surveys/popest/datasets/2020-2024/counties/totals/co-est2024-alldata.csv",
    "US.zip": "https://download.geonames.org/export/zip/US.zip",
}
STATE_FIPS = {"AZ": "04", "GA": "13", "OH": "39", "TX": "48"}
RATING_AREAS = {"AZ": 7, "GA": 16, "OH": 17, "TX": 27}
AREA_CODES = {
    "AZ": ("602", "480", "520", "928"),
    "GA": ("404", "770", "706", "912"),
    "OH": ("614", "216", "513", "419"),
    "TX": ("214", "713", "512", "210"),
}


@dataclass(frozen=True, slots=True)
class Place:
    state: str
    zip_code: str
    fips_code: str
    county_name: str
    rating_area: str  # for example AZ-04
    city: str
    latitude: float
    longitude: float
    weight: float


class Geography:
    def __init__(self, places: list[Place]) -> None:
        self.places = places
        self.by_state: dict[str, list[Place]] = {}
        for place in places:
            self.by_state.setdefault(place.state, []).append(place)

    def areas(self, state: str) -> list[str]:
        return sorted({p.rating_area for p in self.by_state[state]})


def download(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, url in SOURCES.items():
        target = folder / name
        if not target.exists():
            print(f"Downloading {url}")
            with urllib.request.urlopen(url, timeout=120) as response:
                target.write_bytes(response.read())


def _group_neighbours(points: np.ndarray, groups: int, rng: Random) -> np.ndarray:
    """k-means on county centres: every county joins the nearest of `groups` centres."""
    centres = points[rng.np.choice(len(points), size=min(groups, len(points)), replace=False)]
    labels = np.zeros(len(points), dtype=int)
    for _ in range(50):
        labels = ((points[:, None, :] - centres[None]) ** 2).sum(-1).argmin(1)
        moved = np.array(
            [points[labels == g].mean(0) if (labels == g).any() else centres[g] for g in range(len(centres))]
        )
        if np.allclose(moved, centres):
            break
        centres = moved
    return labels


def load(folder: Path, states: tuple[str, ...], pairs_per_state: int, rng: Random) -> Geography:
    download(folder)
    pairs = pd.read_csv(folder / "zcta_county.txt", sep="|", dtype=str, encoding="utf-8-sig").dropna(
        subset=["GEOID_ZCTA5_20"]
    )
    pairs = pairs.rename(
        columns={
            "GEOID_ZCTA5_20": "zip_code",
            "GEOID_COUNTY_20": "fips_code",
            "NAMELSAD_COUNTY_20": "county_name",
        }
    )
    land = pairs["AREALAND_PART"].astype(float)
    # Skip slivers: a ZIP that only touches a county by a few metres.
    pairs = pairs[land / land.groupby(pairs["zip_code"]).transform("sum") > 0.05]
    population = pd.read_csv(folder / "county_population.csv", dtype=str, encoding="latin-1")
    population["fips_code"] = population["STATE"] + population["COUNTY"]
    people = population.set_index("fips_code")["POPESTIMATE2024"].astype(float)
    with zipfile.ZipFile(folder / "US.zip") as archive:
        names = (
            pd.read_csv(io.BytesIO(archive.read("US.txt")), sep="\t", header=None, dtype=str)
            .rename(columns={1: "zip_code", 2: "city", 9: "latitude", 10: "longitude"})[
                ["zip_code", "city", "latitude", "longitude"]
            ]
            .drop_duplicates("zip_code")
        )
    pairs = pairs.merge(names, on="zip_code")
    pairs["latitude"] = pairs["latitude"].astype(float)
    pairs["longitude"] = pairs["longitude"].astype(float)

    places: list[Place] = []
    for state in states:
        here = pairs[pairs["fips_code"].str[:2] == STATE_FIPS[state]].reset_index(drop=True)
        here["weight"] = here["fips_code"].map(people) / here.groupby("fips_code")["zip_code"].transform(
            "count"
        )
        counties = here.groupby("fips_code")[["latitude", "longitude"]].mean()
        labels = _group_neighbours(counties.to_numpy(), RATING_AREAS[state], rng)
        # Number the areas from the most to the least populated, so the numbers are stable.
        size = (
            pd.Series(labels, counties.index)
            .to_frame("g")
            .assign(p=lambda d: d.index.map(people))
            .groupby("g")["p"]
            .sum()
        )
        number = {g: i + 1 for i, g in enumerate(size.sort_values(ascending=False).index)}
        area = {c: f"{state}-{number[g]:02d}" for c, g in zip(counties.index, labels, strict=True)}
        here["rating_area"] = here["fips_code"].map(area)
        chosen = _choose_pairs(here, pairs_per_state, rng)
        places += [
            Place(
                state, r.zip_code, r.fips_code, r.county_name, r.rating_area, r.city,
                round(r.latitude, 5), round(r.longitude, 5), float(r.weight),
            )
            for r in here.loc[chosen].sort_values(["zip_code", "fips_code"]).itertuples()
        ]  # fmt: skip
    return Geography(places)


def _choose_pairs(here: pd.DataFrame, count: int, rng: Random) -> list[int]:
    """Mostly populated places, but every rating area is present, and some ZIPs span two counties."""
    chosen: list[int] = []
    split = here[here.duplicated("zip_code", keep=False)].sort_values("weight", ascending=False)
    for zip_code in split["zip_code"].drop_duplicates().head(max(2, count // 15)):
        chosen += here.index[here["zip_code"] == zip_code].tolist()
    for _, area in here.groupby("rating_area"):
        if count >= 100:
            chosen += area.sort_values("weight", ascending=False).index[:2].tolist()
    chosen = list(dict.fromkeys(chosen))[:count]
    rest = here.index.difference(chosen)
    p = here.loc[rest, "weight"] / here.loc[rest, "weight"].sum()
    if len(chosen) < count:
        chosen += rng.np.choice(rest, size=count - len(chosen), replace=False, p=p).tolist()
    return chosen
