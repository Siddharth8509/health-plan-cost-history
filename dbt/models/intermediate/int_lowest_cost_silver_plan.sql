-- One row per employee and month: the cheapest silver plan at the address where the employee lived that month,
-- for the employee alone. This is the plan the law compares an allowance with.
-- Only plans on the public exchange count, and only while the insurer really sold them.
with silver_plans as (
    select
        plan_id,
        plan_year,
        plan_name,
        issuer_name,
        available_from,
        available_to
    from {{ ref('stg_medical_plans') }}
    where metal_level = 'Silver'
      and is_sold_on_exchange
),

ranked as (
    select
        m.employee_id,
        m.month,
        s.plan_id,
        s.plan_name,
        s.issuer_name,
        p.county_name,
        p.rating_area,
        p.base_premium,
        row_number() over (partition by m.employee_id, m.month order by p.base_premium, s.plan_id) as price_order,
        count(*) over (partition by m.employee_id, m.month) as silver_plans_available
    from {{ ref('int_employee_months') }} as m
    join {{ ref('int_employee_attributes_by_month') }} as a
        on a.employee_id = m.employee_id
       and a.month = m.month
    join {{ ref('stg_plan_pricing_zip') }} as p
        on p.plan_year = m.plan_year
       and p.zip_code = a.zip_code
       and p.fips_code = a.fips_code
       and p.age = {{ rating_age('m.age_at_plan_start') }}
    join silver_plans as s
        on s.plan_id = p.plan_id
       and s.plan_year = p.plan_year
       and s.available_from <= m.month
       and (s.available_to is null or s.available_to > m.month)
)

select
    employee_id,
    month,
    plan_id,
    plan_name,
    issuer_name,
    county_name,
    rating_area,
    base_premium as premium,
    silver_plans_available
from ranked
where price_order = 1
