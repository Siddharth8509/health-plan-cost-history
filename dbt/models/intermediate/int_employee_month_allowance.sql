-- One row per employee and month with an allowance: what the employer pays an employee without family,
-- for the class the employee was in, by the amounts that were valid on the 1st of that month.
with versions as (
    select
        *,
        row_number() over (partition by allowance_model_item_id order by valid_from, change_seq) = 1 as is_first_version
    from {{ ref('stg_allowance_model_item_history') }}
    where family_unit = 'EMPLOYEE_ONLY'
),

candidates as (
    select
        m.employee_id,
        m.month,
        i.allowance_model_item_id,
        i.monthly_allowance,
        i.age_from,
        -- The same moment for every amount that was valid on the 1st. Later for one that was entered afterwards.
        greatest(i.valid_from, m.as_of) as valid_since
    from {{ ref('int_employee_months') }} as m
    join {{ ref('int_employee_attributes_by_month') }} as a
        on a.employee_id = m.employee_id
       and a.month = m.month
    join {{ ref('stg_allowance_model') }} as am
        on am.employer_id = m.employer_id
       and am.plan_year = m.plan_year
       and {{ was_there('am.deleted_at', 'm.as_of') }}
    join versions as i
        on i.allowance_model_id = am.allowance_model_id
       -- Both are free text in the application, with no ID between them.
       and lower(trim(i.employee_class)) = lower(trim(a.employee_class))
       and m.age_at_plan_start between i.age_from and i.age_to
       and (i.valid_from <= m.as_of or i.is_first_version)
       and i.valid_to > m.as_of
),

ranked as (
    select
        employee_id,
        month,
        allowance_model_item_id,
        monthly_allowance,
        -- What was valid on the 1st goes first. An amount that was entered late only counts when there was none; the
        -- application makes a new row when somebody replaces an amount. Bands shouldn't overlap. If they do, the band
        -- that starts highest wins, as in the application.
        row_number() over (
            partition by employee_id, month
            order by valid_since, age_from desc, allowance_model_item_id
        ) as band_order,
        min(monthly_allowance) over (partition by employee_id, month, valid_since)
            <> max(monthly_allowance) over (partition by employee_id, month, valid_since) as has_conflicting_bands
    from candidates
)

select
    employee_id,
    month,
    allowance_model_item_id,
    monthly_allowance,
    has_conflicting_bands
from ranked
where band_order = 1
