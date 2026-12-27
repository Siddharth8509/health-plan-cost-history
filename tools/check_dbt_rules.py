"""Checks the dbt models against project naming and layout rules. No database, no dbt: it only reads the files.

python -m tools.check_dbt_rules
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

MODELS = Path(__file__).resolve().parents[1] / "dbt" / "models"
PREFIX = {"staging": "stg_", "intermediate": "int_", "marts": "mrt_"}
KEY_TESTS = {"unique", "dbt_utils.unique_combination_of_columns"}
PERSONAL = ("first_name", "last_name", "email", "phone_number", "phone", "address", "date_of_birth", "ssn")
# What may be done with personal data in a report: shorten it, or work out an age
ALLOWED = re.compile(r"\{\{\s*(mask_name|mask_email|age_on)\(.*?\)\s*\}\}(\s+as\s+\w+)?", re.DOTALL)


def without_comments(sql: str) -> str:
    return re.sub(r"--[^\n]*|/\*.*?\*/|\{#.*?#\}", "", sql, flags=re.DOTALL)


def sql_problems(layer: str, name: str, sql: str) -> list[str]:
    """The rules that can be seen in the SQL of one model."""
    found = []
    code = without_comments(sql)
    if not name.startswith(PREFIX[layer]):
        found.append(f"a model in {layer}/ is called {PREFIX[layer]}...")
    if layer != "staging" and not sql.lstrip().startswith("--"):
        found.append("starts with a comment that says what one row is")
    if layer == "staging" and "ref(" in code:
        found.append("staging reads a source, not another model")
    if layer != "staging" and "source(" in code:
        found.append("only staging reads a source; use the stg_ model")
    if re.search(r"\b(from|join)\s+[a-z_]+\.[a-z_]+", code, re.IGNORECASE):
        found.append("tables are named with ref() or source(), never directly")
    if re.search(r"\bcurrent_date\b|\bnow\(\)", code, re.IGNORECASE):
        found.append("use the macro today(), so that unit tests can choose the day")
    last_select = re.split(r"\n\s*from\b", code[max(code.rfind("\nselect"), 0) :])[0]
    if layer != "intermediate" and re.search(r"(^|select|,)\s*(\w+\.)?\*", last_select, re.MULTILINE):
        found.append("the last select names its columns")
    if layer == "marts":
        rest = ALLOWED.sub("", last_select)
        found += [f"personal data without a mask: {c}" for c in PERSONAL if re.search(rf"\b{c}\b", rest)]
    return found


def yaml_problems(described: dict[str, dict], name: str) -> list[str]:
    """Every model is described and has a test on its key."""
    model = described.get(name)
    if model is None:
        return ["has no entry in a .yml file"]
    found = [] if model.get("description") else ["has no description"]
    tests = list(model.get("data_tests", []))
    for column in model.get("columns", []):
        tests += column.get("data_tests", [])
    if not KEY_TESTS & {t if isinstance(t, str) else next(iter(t)) for t in tests}:
        found.append("no test says what makes a row unique")
    return found


def main() -> int:
    described: dict[str, dict] = {}
    for file in MODELS.rglob("*.yml"):
        for model in (yaml.safe_load(file.read_text(encoding="utf-8")) or {}).get("models", []):
            described[model["name"]] = model
    problems = checked = 0
    for file in sorted(MODELS.rglob("*.sql")):
        checked += 1
        layer = file.relative_to(MODELS).parts[0]
        found = sql_problems(layer, file.stem, file.read_text(encoding="utf-8")) + yaml_problems(
            described, file.stem
        )
        for text in found:
            print(f"{file.stem}: {text}")
        problems += len(found)
    print(f"{checked} models checked, {problems} problems")
    return 1 if problems or not checked else 0


if __name__ == "__main__":
    sys.exit(main())
