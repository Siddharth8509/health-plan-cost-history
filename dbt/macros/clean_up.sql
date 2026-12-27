{# dbt makes a small table for every unit test and drops it afterwards. When the test query itself breaks (Trino out of memory,
   a restart), the table stays, and every later build fails with "already exists". So look for leftovers before each run.
   Only one build runs at a time, and nothing else in our schema has such a name. #}
{% macro drop_leftovers_of_unit_tests() -%}
{%- if execute and flags.WHICH in ('build', 'test') -%}
    {%- set leftovers = run_query(
        "select table_name from " ~ target.database ~ ".information_schema.tables where table_schema = '" ~ target.schema
        ~ "' and table_name like 'ut\\_%\\_\\_dbt\\_tmp' escape '\\'"
    ) -%}
    {%- for row in leftovers -%}
        {%- do run_query("drop table if exists " ~ target.database ~ "." ~ target.schema ~ "." ~ row[0]) -%}
    {%- endfor -%}
{%- endif -%}
{%- endmacro %}
