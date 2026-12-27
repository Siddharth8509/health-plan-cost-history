{# Personal data in a report is shortened unless the setting `mask_personal_data` says otherwise.
   Enough is left to recognise a person you already know, not enough to look somebody up. #}
{% macro mask_name(column) -%}
{%- if var('mask_personal_data') -%}
concat(substr({{ column }}, 1, 1), '***')
{%- else -%}
{{ column }}
{%- endif -%}
{%- endmacro %}

{% macro mask_email(column) -%}
{%- if var('mask_personal_data') -%}
regexp_replace({{ column }}, '^(.)[^@]*', '$1***')
{%- else -%}
{{ column }}
{%- endif -%}
{%- endmacro %}
