"""The rule check for dbt models notices each mistake."""

import pytest

from tools.check_dbt_rules import sql_problems, yaml_problems

GOOD_MART = "-- One row per employee.\nselect\n    e.employee_id,\n    {{ mask_name('e.last_name') }} as last_name\nfrom {{ ref('stg_employee') }} as e\n"


def test_a_good_model_has_no_problem():
    assert sql_problems("marts", "mrt_people", GOOD_MART) == []


@pytest.mark.parametrize(
    ("layer", "name", "sql", "message"),
    [
        ("marts", "people", GOOD_MART, "is called mrt_"),
        ("marts", "mrt_a", GOOD_MART.replace("-- One row per employee.\n", ""), "starts with a comment"),
        ("marts", "mrt_a", GOOD_MART.replace("ref('stg", "source('gold', 'stg"), "only staging reads a source"),
        ("staging", "stg_a", "select id from {{ ref('stg_b') }}", "staging reads a source"),
        ("staging", "stg_a", "select id from gold.employee", "never directly"),
        ("staging", "stg_a", "select * from {{ source('gold', 'employee') }}", "names its columns"),
        ("marts", "mrt_a", GOOD_MART.replace("e.employee_id", "current_date as day"), "macro today()"),
        ("marts", "mrt_a", GOOD_MART.replace("{{ mask_name('e.last_name') }} as last_name", "e.last_name,\n    e.id"), "without a mask"),
        ("marts", "mrt_a", GOOD_MART.replace("{{ mask_name('e.last_name') }} as last_name", "e.last_name"), "without a mask"),
        ("marts", "mrt_a", GOOD_MART.replace("{{ mask_name('e.last_name') }} as last_name", "e.last_name as surname"), "without a mask"),
        ("marts", "mrt_a", GOOD_MART.replace("e.employee_id", "e.ssn"), "without a mask"),
        ("marts", "mrt_a", GOOD_MART.replace("e.employee_id", "e.eligible_from,\n    e.*"), "names its columns"),
    ],
)  # fmt: skip
def test_mistakes_in_sql_are_found(layer, name, sql, message):
    assert any(message in problem for problem in sql_problems(layer, name, sql))


def test_a_model_needs_a_description_and_a_key_test():
    key = {"name": "id", "data_tests": ["unique", "not_null"]}
    assert yaml_problems({"a": {"description": "x", "columns": [key]}}, "a") == []
    assert yaml_problems({}, "a") == ["has no entry in a .yml file"]
    assert len(yaml_problems({"a": {"columns": [{"name": "id", "data_tests": ["not_null"]}]}}, "a")) == 2
