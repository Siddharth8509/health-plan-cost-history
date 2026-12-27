-- The report says which deductible and yearly limit somebody was promised. It finds them in the snapshot. The application
-- wrote down on its own what it showed at that moment, for a family twice the amount of one person. The two must agree.
-- On the day of a correction they can differ: the website and the vendor's file don't change in the same minute.
{{ config(warn_if='>0', error_if='>' ~ var('too_many_wrong_rows')) }}
select
    r.onboarding_period_id,
    r.deductible_when_chosen,
    b.deductible_shown,
    r.max_out_of_pocket_when_chosen,
    b.max_out_of_pocket_shown
from {{ ref('mrt_main_enrollment_report') }} as r
join {{ ref('stg_benefit') }} as b
    on b.onboarding_period_id = r.onboarding_period_id
   and b.benefit_type = 'MAJOR_MEDICAL'
where r.is_submitted
  and r.plan_id is not null
  and not coalesce(
      b.deductible_shown = r.deductible_when_chosen * if(r.people_covered > 1, 2, 1)
      and b.max_out_of_pocket_shown = r.max_out_of_pocket_when_chosen * if(r.people_covered > 1, 2, 1),
      false
  )
  and not exists (
      select 1 from {{ ref('snp_medical_plans') }} as v
      where v.plan_id = r.plan_id
        and v.plan_year = r.plan_year
        and abs(date_diff('hour', v.dbt_valid_from, r.submitted_at)) < 24
  )
