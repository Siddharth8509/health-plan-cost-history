-- "Incomplete record" and "No percentage yet" are honest answers, but only when something really is missing. When a join
-- breaks, everybody would get one of them, and no other test would notice.
select
    r.employee_id,
    r.month,
    r.affordability
from {{ ref('mrt_affordability_report') }} as r
left join {{ ref('int_employee_attributes_by_month') }} as a
    on a.employee_id = r.employee_id
   and a.month = r.month
where (r.affordability = 'No percentage yet'
       and r.plan_year in (select plan_year from {{ ref('affordability_threshold_by_year') }} where percent_of_income is not null))
   or (r.affordability = 'Incomplete record'
       and r.age_at_plan_start is not null
       and a.employee_class is not null
       and a.zip_code is not null
       and a.salary is not null
       and a.wage_type in ('SALARY', 'HOURLY')
       and a.employment_type in ('FULL_TIME', 'PART_TIME'))
