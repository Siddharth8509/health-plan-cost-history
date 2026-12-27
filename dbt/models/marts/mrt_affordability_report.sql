-- One row per employee and month: is the employer's allowance enough to make the cheapest silver plan affordable?
--
-- The rule (26 CFR 1.36B-2(c)(5), for allowances instead of a group plan): what the employee has to add to buy the
-- cheapest silver plan for themselves may not be more than a yearly percentage of income. Income is the rate of pay.
-- Everybody gets an answer, because it matters to every employee: only without an affordable allowance can they get tax
-- credits instead. A fine is only possible for full-time employees of large employers (can_be_fined, 26 USC 4980H). No
-- allowance at all is the clearest case of that, not an exception.
with employer_versions as (
    select
        *,
        row_number() over (partition by employer_id order by valid_from, change_seq) = 1 as is_first_version
    from {{ ref('stg_employer_history') }}
),

calculated as (
    select
        m.*,
        a.employee_class,
        a.employment_type,
        a.wage_type,
        a.monthly_income,
        a.state,
        a.zip_code,
        a.was_entered_late,
        s.plan_id as silver_plan_id,
        s.plan_name as silver_plan_name,
        s.issuer_name as silver_plan_issuer,
        s.premium as silver_plan_premium,
        s.county_name,
        s.rating_area,
        coalesce(s.silver_plans_available, 0) as silver_plans_available,
        w.monthly_allowance,
        -- As it was then. When a company grows, last year's months don't become the months of a large employer.
        v.is_applicable_large_employer,
        t.percent_of_income,
        {{ affordable_limit('a.monthly_income', 't.percent_of_income') }} as most_the_employee_may_pay,
        greatest(s.premium - w.monthly_allowance, 0) as employee_pays
    from {{ ref('int_employee_months') }} as m
    join {{ ref('int_employee_attributes_by_month') }} as a
        on a.employee_id = m.employee_id
       and a.month = m.month
    left join employer_versions as v
        on v.employer_id = m.employer_id
       and (v.valid_from <= m.as_of or v.is_first_version)
       and v.valid_to > m.as_of
    left join {{ ref('affordability_threshold_by_year') }} as t
        on t.plan_year = m.plan_year
    left join {{ ref('int_lowest_cost_silver_plan') }} as s
        on s.employee_id = m.employee_id
       and s.month = m.month
    left join {{ ref('int_employee_month_allowance') }} as w
        on w.employee_id = m.employee_id
       and w.month = m.month
),

answered as (
    select
        *,
        case
            -- Without these nobody can say anything, not even that there is no allowance.
            when age_at_plan_start is null or employee_class is null or zip_code is null then 'Incomplete record'
            when monthly_allowance is null then 'No allowance for this class'
            when silver_plan_id is null then 'No silver plan at this address'
            when monthly_income is null then 'Incomplete record'
            -- The IRS publishes it every summer for the next year, and somebody has to add it to the seed.
            when percent_of_income is null then 'No percentage yet'
            when employee_pays <= most_the_employee_may_pay then 'Affordable'
            else 'Not affordable'
        end as affordability
    from calculated
)

select
    c.employee_id,
    c.month,
    c.plan_year,
    c.is_forecast,

    -- employer
    c.employer_id,
    e.employer_name,
    e.industry,
    c.is_applicable_large_employer,

    -- the employee on the 1st of the month
    {{ mask_name('p.first_name') }} as first_name,
    {{ mask_name('p.last_name') }} as last_name,
    c.employee_class,
    c.employment_type,
    c.wage_type,
    c.state,
    c.zip_code,
    c.county_name,
    c.rating_area,
    c.age_at_plan_start,
    c.monthly_income,
    c.was_entered_late,

    -- the cheapest silver plan there
    c.silver_plan_id,
    c.silver_plan_name,
    c.silver_plan_issuer,
    c.silver_plan_premium,
    c.silver_plans_available,

    -- the answer
    c.monthly_allowance,
    c.employee_pays,
    c.percent_of_income,
    c.most_the_employee_may_pay,
    c.affordability,
    greatest(c.employee_pays - c.most_the_employee_may_pay, 0) as allowance_missing,
    coalesce(c.is_applicable_large_employer and c.employment_type = 'FULL_TIME', false)
        and c.affordability in ('Not affordable', 'No allowance for this class') as can_be_fined
from answered as c
join {{ ref('int_employers') }} as e
    on e.employer_id = c.employer_id
join {{ ref('stg_employee') }} as p
    on p.employee_id = c.employee_id
