-- One row per enrollment (onboarding period), with its medical plan if there is one, and where it stands.
with medical_plans as (
    -- The application allows one medical plan per enrollment. If there are two all the same, everybody would count twice.
    -- So the plan that counts is the one somebody chose, that still runs, and that was chosen last. The test
    -- assert_one_medical_plan_per_enrollment names those enrollments.
    select
        *,
        row_number() over (
            partition by onboarding_period_id
            order by if(benefit_status = 'IN_CART', 1, 0), if(benefit_status = 'ENDED', 1, 0), submitted_at desc nulls last, benefit_id
        ) as plan_order
    from {{ ref('stg_benefit') }}
    where benefit_type = 'MAJOR_MEDICAL'
),

records as (
    select
        p.onboarding_period_id,
        p.onboarding_period_type,
        p.employee_id,
        p.employer_id,
        year(p.effective_from) as plan_year,
        p.employee_class,
        p.is_special_enrollment,
        p.is_waived,
        p.waived_at,
        p.waived_reason,
        p.last_user_login,
        p.allowance,
        p.onboarding_from,
        p.onboarding_until,
        p.effective_from as coverage_start,
        p.effective_until as coverage_end,
        p.created_at,
        b.benefit_id,
        b.benefit_status,
        b.submission_type,
        b.plan_id,
        b.plan_name,
        b.carrier_name,
        b.plan_market,
        b.is_hsa_eligible,
        b.premium,
        b.employee_monthly_contribution,
        b.employer_monthly_contribution,
        b.auto_pay_status,
        b.initial_premium_payment_status,
        b.submitted_at,
        b.application_sent_at,
        b.enrollment_confirmed_at,
        {{ enrollment_status('p.is_active', 'p.is_waived', 'p.last_user_login', 'p.onboarding_until', 'p.effective_from',
                             'p.effective_until', 'b.benefit_status', 'b.enrollment_confirmed_at') }} as enrollment_status
    from {{ ref('stg_onboarding_period') }} as p
    left join medical_plans as b
        on b.onboarding_period_id = p.onboarding_period_id
       and b.plan_order = 1
)

select
    *,
    -- Past the cart and not waived: somebody really chose this plan. Also when it was cancelled later.
    not is_waived and coalesce(benefit_status, 'IN_CART') <> 'IN_CART' as is_submitted,
    enrollment_status in ('Enrollment Confirmed', 'Coverage Active')
        and {{ today() }} between coverage_start and coverage_end as is_covered_today
from records
