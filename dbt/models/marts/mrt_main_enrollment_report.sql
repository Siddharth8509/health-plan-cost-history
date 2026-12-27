-- One row per enrollment: who chose what, what it costs, where it stands, and whether our advice was followed.
with enrollments as (
    select
        r.*,
        c.employer_name,
        c.industry,
        c.sector,
        c.employer_state,
        c.is_applicable_large_employer,
        row_number() over (
            partition by r.employee_id
            order by r.coverage_start desc, r.created_at desc, r.onboarding_period_id
        ) = 1 as is_latest_enrollment,
        -- Some choices the application makes itself, for example when a child turns 26. Nobody looked at our advice then.
        r.is_submitted and coalesce(r.submission_type, 'NA') <> 'AUTOMATIC' as was_chosen_by_people
    from {{ ref('int_enrollment_records') }} as r
    join {{ ref('int_employers') }} as c
        on c.employer_id = r.employer_id
),

last_year as (
    -- The last plan that really insured somebody in a year. A plan typed in by hand has no ID, so it can't be compared.
    select
        employee_id,
        plan_year,
        max_by(plan_id, (coverage_start, created_at)) as plan_id
    from {{ ref('int_enrollment_records') }}
    where {{ is_real_coverage('enrollment_status') }}
    group by employee_id, plan_year
),

plan_versions as (
    select
        plan_id,
        plan_year,
        medical_deductible_individual as deductible,
        medical_maximum_out_of_pocket_individual as max_out_of_pocket,
        dbt_valid_from,
        dbt_valid_to,
        row_number() over (partition by plan_id, plan_year order by dbt_valid_from) = 1 as is_first_version
    from {{ ref('snp_medical_plans') }}
)

select
    -- what this row is
    e.onboarding_period_id,
    e.plan_year,
    e.onboarding_period_type as enrollment_type,
    e.is_special_enrollment,
    e.is_latest_enrollment,

    -- employer
    e.employer_id,
    e.employer_name,
    e.industry,
    e.sector,
    e.employer_state,
    e.is_applicable_large_employer,

    -- employee and household
    e.employee_id,
    {{ mask_name('p.first_name') }} as first_name,
    {{ mask_name('p.last_name') }} as last_name,
    {{ mask_email('p.email') }} as email,
    e.employee_class,
    h.employment_type,
    p.hire_date,
    p.termination_date,
    h.state as employee_state,
    h.zip_code as employee_zip_code,
    {{ age_on('p.date_of_birth', 'e.coverage_start') }} as age_at_coverage_start,
    h.household_size,
    h.household_family_unit,
    h.people_covered,
    h.covered_family_unit,

    -- where it stands
    e.enrollment_status,
    e.is_submitted,
    e.is_covered_today,
    e.waived_reason,
    e.onboarding_from as window_opened_on,
    e.onboarding_until as window_closes_on,
    e.last_user_login as last_login_at,
    e.submitted_at,
    date_diff('day', e.onboarding_from, {{ business_date('if(e.is_waived, e.waived_at, e.submitted_at)') }}) as days_until_decision,
    e.submission_type,
    e.application_sent_at,
    e.enrollment_confirmed_at,
    e.coverage_start,
    e.coverage_end,

    -- the plan
    e.plan_id,
    e.plan_name,
    e.carrier_name,
    now.metal_level,
    now.network_type,
    e.plan_market,
    e.is_hsa_eligible,
    case
        when not e.is_submitted or e.plan_id is null or before.plan_id is null then 'Not applicable'
        when before.plan_id = e.plan_id then 'Same plan'
        else 'Different plan'
    end as compared_with_last_year,

    -- what it costs per month
    e.premium,
    e.employer_monthly_contribution,
    e.employee_monthly_contribution,
    e.allowance,
    cast(least(e.employer_monthly_contribution / nullif(e.allowance, 0), 1) as decimal(5, 4)) as share_of_allowance_used,
    e.auto_pay_status,
    e.initial_premium_payment_status,

    -- our advice
    case when e.was_chosen_by_people and best.plan_id is not null then chosen.recommendation_rank is not null end as chose_a_recommended_plan,
    case when e.was_chosen_by_people then chosen.recommendation_rank end as rank_of_chosen_plan,
    best.plan_id as top_pick_plan_id,
    best_plan.plan_name as top_pick_plan_name,
    best.label as top_pick_label,
    best.monthly_premium as top_pick_premium,
    best.expected_yearly_cost as top_pick_expected_yearly_cost,
    best.plans_compared,

    -- did the insurer change the plan after somebody chose it?
    seen.deductible as deductible_when_chosen,
    now.deductible as deductible_now,
    seen.max_out_of_pocket as max_out_of_pocket_when_chosen,
    now.max_out_of_pocket as max_out_of_pocket_now,
    coalesce(seen.deductible <> now.deductible or seen.max_out_of_pocket <> now.max_out_of_pocket, false) as was_plan_corrected,
    coalesce(not now.is_available, false) as was_plan_withdrawn

from enrollments as e
join {{ ref('stg_employee') }} as p
    on p.employee_id = e.employee_id
join {{ ref('int_enrollment_household') }} as h
    on h.onboarding_period_id = e.onboarding_period_id
left join {{ ref('stg_medical_plans') }} as now
    on now.plan_id = e.plan_id
   and now.plan_year = e.plan_year
left join plan_versions as seen
    on seen.plan_id = e.plan_id
   and seen.plan_year = e.plan_year
   and e.is_submitted
   and (seen.dbt_valid_from <= e.submitted_at or seen.is_first_version)
   and (seen.dbt_valid_to > e.submitted_at or seen.dbt_valid_to is null)
left join {{ ref('stg_plan_recommendations') }} as chosen
    on chosen.onboarding_period_id = e.onboarding_period_id
   and chosen.plan_id = e.plan_id
left join {{ ref('stg_plan_recommendations') }} as best
    on best.onboarding_period_id = e.onboarding_period_id
   and best.recommendation_rank = 1
left join {{ ref('stg_medical_plans') }} as best_plan
    on best_plan.plan_id = best.plan_id
   and best_plan.plan_year = best.plan_year
left join last_year as before
    on before.employee_id = e.employee_id
   and before.plan_year = e.plan_year - 1
