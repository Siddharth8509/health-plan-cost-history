"""Writes the Grafana dashboards to monitoring/grafana/dashboards/*.json, and tells every alert the number of its card.

python -m tools.dashboards            write them
python -m tools.dashboards --check    fail if a file differs from what this program would write

An alert links to the card that explains it. Grafana wants the number of the card, and the numbers move whenever a card
is added. So rules.yml has the title of the card behind the number, and this program fills in the number.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from tools.dashboards import DASHBOARDS

GRAFANA = Path(__file__).resolve().parents[2] / "monitoring" / "grafana"
FOLDER = GRAFANA / "dashboards"
RULES = GRAFANA / "provisioning" / "alerting" / "rules.yml"
CARD_OF_AN_ALERT = re.compile(r'(__dashboardUid__: (\w+)\n +__panelId__: )"\d+"  # (.+)')


def with_card_numbers(rules: str, boards: dict[str, dict]) -> str:
    numbers = {
        (name, card["title"]): card["id"] for name, board in boards.items() for card in board["panels"]
    }

    def fill_in(link: re.Match[str]) -> str:
        start, page, title = link.groups()
        if (page, title) not in numbers:
            raise SystemExit(f'rules.yml: the page {page} has no card "{title}"')
        return f'{start}"{numbers[page, title]}"  # {title}'

    filled, links = CARD_OF_AN_ALERT.subn(fill_in, rules)
    if links != rules.count("__panelId__:"):
        raise SystemExit('rules.yml: every __panelId__ needs the title of its card behind it: "8"  # Title')
    return filled


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--check", action="store_true")
    check = parser.parse_args().check
    boards = {name: build() for name, build in DASHBOARDS.items()}
    found = {file: file.read_text(encoding="utf-8") for file in [*FOLDER.glob("*.json"), RULES]}
    wanted = {FOLDER / f"{name}.json": json.dumps(board, indent=1) + "\n" for name, board in boards.items()}
    wanted[RULES] = with_card_numbers(found[RULES], boards)
    different = sorted(file for file in wanted | found if wanted.get(file) != found.get(file))
    if check:
        if different:
            names = ", ".join(file.name for file in different)
            print(f"Not up to date: {names}. Run: python -m tools.dashboards")
        return 1 if different else 0
    for file in different:
        if file in wanted:
            file.write_text(wanted[file], encoding="utf-8", newline="\n")
        else:
            file.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
