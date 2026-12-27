-- Counted a second way: every month in which an employee of a real employer was eligible has a row, and there is no row for
-- any other month. The report once lost the first months of people who had come back.
-- This test reads the history itself and not our models. What is missing there would be missing here too, and nobody would
-- see it. So the rules are written down once more: what was deleted counts for the months before that, unless it was a typing
-- mistake: entered and deleted within a month.
{%- set tables = {
    'employer': ['name', 'is_demo', 'signup_status'],
    'employee': ['employer_id', 'eligible_from', 'eligible_until'],
    'eligibility_history': ['employee_id', 'employer_id', 'eligible_from', 'eligible_until'],
    'open_enrollment_period': ['employer_id', 'effective_from', 'effective_until'],
} %}
with
{% for table, columns in tables.items() %}
{{ table }}_at_last as (
    select
        id,
        {%- for column in columns %}
        max_by({{ column }}, _change_seq) as {{ column }},
        {%- endfor %}
        if(bool_or(_is_active), timestamp '9999-12-31 00:00:00 UTC', max(_valid_to)) as gone_at
    from {{ source('silver', table) }}
    group by id
    having bool_or(_is_active) or date_diff('second', min(created_at), max(_valid_to)) >= 31 * 24 * 3600
),
{% endfor %}
periods as (
    select id as employee_id, employer_id, eligible_from, eligible_until, gone_at from employee_at_last
    union all
    select employee_id, employer_id, eligible_from, eligible_until, gone_at from eligibility_history_at_last
),

calendar as (
    select
        cast(day as date) as month,
        with_timezone(cast(day as timestamp(6)), '{{ var("business_time_zone") }}') as starts_at
    from unnest(sequence(date '{{ var("first_month") }}', {{ last_month() }}, interval '1' day)) as t (day)
    where day_of_month(day) = 1
),

expected as (
    select distinct
        p.employee_id,
        d.month
    from periods as p
    cross join calendar as d
    where try_cast(substr(p.eligible_from, 1, 10) as date) <= d.month
      and coalesce(try_cast(substr(p.eligible_until, 1, 10) as date), date '9999-12-31') >= d.month
      and p.gone_at > least(d.starts_at, current_timestamp)
      and p.employer_id in (
          select id from employer_at_last
          where not is_demo
            and signup_status <> 'PROSPECT'
            and lower(name) not in (select lower(employer_name) from {{ ref('demo_employers') }})
      )
      and exists (
          select 1 from open_enrollment_period_at_last as o
          where o.employer_id = p.employer_id
            and d.month between try_cast(substr(o.effective_from, 1, 10) as date) and try_cast(substr(o.effective_until, 1, 10) as date)
            and o.gone_at > least(d.starts_at, current_timestamp)
      )
),

actual as (
    select employee_id, month from {{ ref('mrt_affordability_report') }}
)

(select *, 'missing in the report' as problem from expected except select *, 'missing in the report' from actual)
union all
(select *, 'should not be in the report' from actual except select *, 'should not be in the report' from expected)
