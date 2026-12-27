-- Nobody can be insured twice on the same day. This names people whose old plan didn't end when the new one began. The
-- totals count them once, with the plan that started last. Many of them mean that the application forgets to end plans.
{{ config(warn_if='>0', error_if='>' ~ var('too_many_wrong_rows')) }}
with insured as (
    select
        onboarding_period_id,
        employee_id,
        coverage_start,
        coverage_end
    from {{ ref('mrt_main_enrollment_report') }}
    where enrollment_status in ('Enrollment Confirmed', 'Coverage Active', 'Coverage Ended')
      and coverage_end >= coverage_start
)

select
    a.employee_id,
    a.onboarding_period_id,
    b.onboarding_period_id as other_onboarding_period_id
from insured as a
join insured as b
    on b.employee_id = a.employee_id
   and b.onboarding_period_id > a.onboarding_period_id
   and b.coverage_start <= a.coverage_end
   and a.coverage_start <= b.coverage_end
