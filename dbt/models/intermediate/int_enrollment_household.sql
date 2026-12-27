-- One row per enrollment: who lives in the household, and who of them the medical plan covers.
with medical_plan_members as (
    -- Through int_enrollment_records, because that decides which plan counts if there are two.
    select c.insured_id
    from {{ ref('stg_benefit_to_insured') }} as c
    join {{ ref('int_enrollment_records') }} as r
        on r.benefit_id = c.benefit_id
)

select
    i.onboarding_period_id,
    count(*) as household_size,
    count(m.insured_id) as people_covered,
    {{ family_unit('i.member_type') }} as household_family_unit,
    {{ family_unit("case when m.insured_id is not null then i.member_type end") }} as covered_family_unit,
    max(case when i.member_type = 'EMPLOYEE' then i.state end) as state,
    max(case when i.member_type = 'EMPLOYEE' then i.zip_code end) as zip_code,
    max(case when i.member_type = 'EMPLOYEE' then i.employment_type end) as employment_type,
    max(case when i.member_type = 'EMPLOYEE' then i.anticipated_care_level end) as employee_care_level
from {{ ref('stg_insured') }} as i
left join medical_plan_members as m
    on m.insured_id = i.insured_id
group by i.onboarding_period_id
