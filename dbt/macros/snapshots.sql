{# Runs before a snapshot. When we read a vendor's text wrongly and repair that, the vendor's own date stays the same. dbt
   only looks at that date, so it would keep the wrong value for ever. A repair of our reading is no new version either:
   the insurer never changed anything. So the open version gets the right content, and keeps its dates.
   The strategy `check` is no way out. It makes the ID of a version from the key and the same date, so the old and the new row
   would get one ID. #}
{% macro repair_open_version(current, key, version_date) -%}
{%- set history = load_relation(this) if execute else none -%}
{%- if history -%}
    {%- set known = adapter.get_columns_in_relation(history) | map(attribute='name') | list -%}
    {%- set shared = [] -%}
    {%- for column in adapter.get_columns_in_relation(current) if column.name in known and column.name not in key -%}
        {%- do shared.append(column.name) -%}
    {%- endfor -%}
    merge into {{ history }} as h
    using {{ current }} as c
        on {% for column in key %}h.{{ column }} = c.{{ column }} and {% endfor -%}
           h.{{ version_date }} = c.{{ version_date }}
       and h.dbt_valid_to is null
    when matched and (
        {#- The columns with an underscore say when our own job wrote the row. They aren't content. #}
        {%- for column in shared if not column.startswith('_') %}
        h.{{ column }} is distinct from c.{{ column }}{{ ' or' if not loop.last }}
        {%- endfor %}
    ) then update set
        {%- for column in shared %}
        {{ column }} = c.{{ column }}{{ ',' if not loop.last }}
        {%- endfor %}
{%- endif -%}
{%- endmacro %}
