-- The application keeps dates as text, so anything can be in there. A text that is no date counts as empty in the reports:
-- without a start somebody isn't eligible, without an end they are until further notice. This names them.
{{ config(warn_if='>0', error_if='>' ~ var('too_many_wrong_rows')) }}
{%- set dates = [
    (source('silver', 'employee'), ['date_of_birth', 'hire_date', 'termination_date', 'eligible_from', 'eligible_until']),
    (source('silver', 'eligibility_history'), ['eligible_from', 'eligible_until']),
    (source('silver', 'open_enrollment_period'), ['effective_from', 'effective_until']),
    (source('gold', 'onboarding_period'), ['onboarding_from', 'onboarding_until', 'effective_from', 'effective_until']),
] %}
{% for table, columns in dates %}
select
    '{{ table.identifier }}' as table_name,
    id,
    column_name,
    value
from {{ table }}
cross join unnest(
    array[{% for column in columns %}'{{ column }}'{{ ', ' if not loop.last }}{% endfor %}],
    array[{% for column in columns %}cast({{ column }} as varchar){{ ', ' if not loop.last }}{% endfor %}]
) as t (column_name, value)
where trim(value) <> ''
  and {{ to_date('value') }} is null
  {%- if table.schema == 'silver' %}
  and _is_active
  {%- endif %}
{{ 'union all' if not loop.last }}
{% endfor %}
