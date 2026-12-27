"""Builds data/excel/hr_app.xlsx and data/excel/plan_feed.xlsx.

python -m tools.data_generator                      the full data set (config/local.yaml)
python -m tools.data_generator --config test.yaml --out data/test
"""

from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from tools.data_generator import profile, workbook
from tools.data_generator.settings import ROOT, Settings
from tools.data_generator.simulation import World, simulate

_world: World


def _write(kind: str, folder: Path) -> dict[str, int]:
    """Runs in a forked process, which sees the finished simulation without copying it."""
    write = {"hr_app.xlsx": workbook.write_hr, "plan_feed.xlsx": workbook.write_plan_feed}[kind]
    return write(_world, folder / kind)


def main() -> int:
    global _world
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="local.yaml")
    parser.add_argument("--out", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    started = time.monotonic()
    _world = simulate(Settings.read(ROOT / "config" / args.config))
    print(f"Simulated in {time.monotonic() - started:.0f} s")
    results = list(profile.checks(_world))
    names = ("hr_app.xlsx", "plan_feed.xlsx")
    with ProcessPoolExecutor(2) as pool:
        counts = dict(zip(names, pool.map(_write, names, [args.out / "excel"] * 2), strict=True))
    profile.write_report(_world, results, counts, args.out / "reports" / "profile.md")
    failed = [c for c in results if not c.passed]
    for c in failed:
        print(f"OUT OF RANGE  {c.topic}: {c.name} is {c.value}, allowed {c.low} to {c.high}")
    print(
        f"{len(results) - len(failed)} of {len(results)} checks passed. Finished in {time.monotonic() - started:.0f} s"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
