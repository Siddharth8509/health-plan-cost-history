-- One row per employee and month: address, class and pay as they were on the 1st of that month (SCD2 lookup).
with versions as (
    select
        *,
        -- An employer sometimes adds an employee a few days late. Before the first version we use the first version.
        row_number() over (partition by employee_id order by valid_from, change_seq) = 1 as is_first_version
    from {{ ref('stg_employee_history') }}
),

by_month as (
    select
        m.employee_id,
        m.month,
        v.employee_class,
        v.employment_type,
        v.wage_type,
        if(v.salary > 0, v.salary) as salary,  -- nobody works for nothing: somebody forgot to fill it in
        v.state,
        v.zip_code,
        v.fips_code,
        v.valid_from > m.as_of as was_entered_late
    from {{ ref('int_employee_months') }} as m
    join versions as v
        on v.employee_id = m.employee_id
       and (v.valid_from <= m.as_of or v.is_first_version)
       and v.valid_to > m.as_of
),

with_first_pay as (
    select
        *,
        case
            -- More hours are no raise, and the pay of a part-time year says nothing about a full-time one, by the hour or
            -- with a salary, because we don't know the hours. So start where full-time work started.
            when employment_type = 'FULL_TIME'
                then first_value(salary) ignore nulls over (partition by employee_id, year(month), employment_type order by month)
            else first_value(salary) ignore nulls over (partition by employee_id, year(month) order by month)
        end as first_salary_this_year
    from by_month
)

select
    employee_id,
    month,
    employee_class,
    employment_type,
    wage_type,
    salary,
    -- The law looks at the pay on the first day of the plan year. A raise afterwards doesn't make a plan affordable;
    -- a pay cut does make it less so.
    {{ monthly_income('least(salary, first_salary_this_year)', 'wage_type', 'employment_type') }} as monthly_income,
    state,
    zip_code,
    fips_code,
    was_entered_late
from with_first_pay
