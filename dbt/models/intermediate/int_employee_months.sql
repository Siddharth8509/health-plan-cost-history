-- One row per employee and month in which the employee could get an allowance.
-- A month counts when the employee is eligible on the 1st and the employer offers coverage that month. What HR deleted
-- since counts for the months before that: those did happen, and somebody may have acted on them.
with months as (
    select
        month,
        -- Everything in the report is looked up as it stood at this moment. A future month shows what we know today.
        least({{ start_of_day('month') }}, cast(current_timestamp(6) at time zone 'UTC' as timestamp(6) with time zone)) as as_of
    from (
        select cast(month as date) as month
        from unnest(sequence(date '{{ var("first_month") }}', {{ last_month() }}, interval '1' month)) as t (month)
    )
),

periods as (
    -- The employee's row only knows the current period. Somebody who left and came back has earlier ones.
    select
        employee_id,
        employer_id,
        eligible_from,
        eligible_until,
        deleted_at
    from {{ ref('stg_employee') }}

    union all

    select
        employee_id,
        employer_id,
        eligible_from,
        eligible_until,
        deleted_at
    from {{ ref('stg_eligibility_history') }}
),

eligible as (
    select distinct
        p.employee_id,
        p.employer_id,
        m.month,
        m.as_of
    from periods as p
    join months as m
        on m.month between p.eligible_from and coalesce(p.eligible_until, date '9999-12-31')
       and {{ was_there('p.deleted_at', 'm.as_of') }}
    join {{ ref('stg_open_enrollment_period') }} as o
        on o.employer_id = p.employer_id
       and m.month between o.effective_from and o.effective_until
       and {{ was_there('o.deleted_at', 'm.as_of') }}
)

select
    m.employee_id,
    m.employer_id,
    m.month,
    year(m.month) as plan_year,
    m.month > {{ today() }} as is_forecast,
    m.as_of,
    -- The rules look at the age on the first month of coverage in the plan year.
    {{ age_on('e.date_of_birth', 'min(m.month) over (partition by m.employee_id, year(m.month))') }} as age_at_plan_start
from eligible as m
join {{ ref('stg_employee') }} as e
    on e.employee_id = m.employee_id
   and {{ was_there('e.deleted_at', 'm.as_of') }}
join {{ ref('int_employers') }} as c
    on c.employer_id = m.employer_id
