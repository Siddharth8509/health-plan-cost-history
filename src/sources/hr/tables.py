"""The 28 tables of the HR application and their primary keys.

Columns and types are not listed here on purpose. They travel with the data (capture writes typed Parquet
files), so a column that the application adds flows through to gold without a code change. ddl/schema.sql has the
columns that somebody has looked at. The daily comparison tells when the application has others.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

SCHEMA = "app"

# Parents before children: the order in which rows can be inserted without breaking a foreign key.
PRIMARY_KEYS: dict[str, tuple[str, ...]] = {
    "user": ("id",),
    "agency": ("id",),
    "agent": ("id",),
    "employer": ("id",),
    "employer_contacts": ("id",),
    "sub_entity": ("id",),
    "sub_entity_2": ("id",),
    "class_definition": ("id",),
    "class_definition_item": ("id",),
    "employee": ("id",),
    "dependent": ("id",),
    "eligibility_history": ("id",),
    "leave_of_absence": ("id",),
    "employee_change_log": ("id",),
    "open_enrollment_period": ("id",),
    "allowance_model": ("id",),
    "allowance_model_item": ("id",),
    "onboarding_period": ("id",),
    "qualifying_life_event": ("id",),
    "insured": ("id",),
    "shopping_preference_option": ("type", "version", "value"),
    "shopping_preference": ("onboarding_period_id", "type"),
    "drug_preference": ("external_id", "onboarding_period_id"),
    "provider_preference": ("npi", "onboarding_period_id"),
    "benefit": ("id",),
    "benefit_to_insured": ("benefit_id", "insured_id"),
    "carrier_application": ("id",),
    "enrollment_activity_log": ("id",),
}
TABLES: tuple[str, ...] = tuple(PRIMARY_KEYS)

# Replaced by a keyed code before anything is written to storage. The tax number of a company is one of them,
# because the owner of a small company may use their own social security number for it.
PII_COLUMNS: frozenset[str] = frozenset({"ssn", "tax_id"})

# Columns that change with every write but say nothing about the record itself.
NOT_BUSINESS_COLUMNS: frozenset[str] = frozenset({"updated_at"})


@cache
def known_columns(table: str) -> frozenset[str]:
    """The columns of a table that somebody has looked at: those in ddl/schema.sql.

    A new one flows to gold all the same. This only says that nobody has decided yet whether it is personal.
    """
    sql = (Path(__file__).parent / "ddl" / "schema.sql").read_text(encoding="utf-8")
    body = re.search(rf'^CREATE TABLE "?{table}"? \((.*?)^\);', sql, re.MULTILINE | re.DOTALL)
    return frozenset(re.findall(r'^ {4}"?(\w+)"? +[a-z]', body[1], re.MULTILINE)) if body else frozenset()
