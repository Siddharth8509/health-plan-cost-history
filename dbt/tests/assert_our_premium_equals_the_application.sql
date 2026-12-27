-- The application and our pipeline calculate a premium separately. For the same plan and the same people they must agree.
-- One premium that somebody corrected by hand is no reason to stop, so this warns first.
{{ config(warn_if='>0', error_if='>' ~ var('too_many_wrong_rows')) }}
select
    onboarding_period_id,
    premium as in_the_application,
    top_pick_premium as in_our_advice
from {{ ref('mrt_main_enrollment_report') }}
where plan_id = top_pick_plan_id
  and people_covered = household_size
  and is_submitted
  and abs(premium - top_pick_premium) >= 0.02
