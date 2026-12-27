{# Iceberg keeps times to the microsecond, but Trino's current_timestamp has milliseconds and a named zone.
   Without this, a dbt snapshot fails when it writes its own dates. #}
{% macro trino__current_timestamp() -%}
    cast(current_timestamp(6) at time zone 'UTC' as timestamp(6) with time zone)
{%- endmacro %}

{# A schema named in the settings is used as it is. dbt itself would call it reports_build_reports_history. #}
{% macro generate_schema_name(custom_schema_name, node) -%}
{{ custom_schema_name | trim if custom_schema_name else target.schema }}
{%- endmacro %}
