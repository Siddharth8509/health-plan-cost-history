-- The application allows one medical plan per enrollment. This names the enrollments with more. The reports use the plan
-- that somebody chose, that still runs, and that was chosen last (int_enrollment_records).
{{ config(warn_if='>0', error_if='>' ~ var('too_many_wrong_rows')) }}
select
    onboarding_period_id,
    count(*) as medical_plans
from {{ ref('stg_benefit') }}
where benefit_type = 'MAJOR_MEDICAL'
group by onboarding_period_id
having count(*) > 1
