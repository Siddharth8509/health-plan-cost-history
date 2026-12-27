-- The totals behind the dashboards: one row per question, company and answer. No names, no personal data.
-- The other two reports have one row per person, and that is more than a dashboard should ever see. After every build
-- these rows are copied to the platform database, where Grafana reads them (src/utils/dbt_runner.py).
with enrollments as (
    select
        employee_id,
        onboarding_period_id,
        plan_year,
        employer_name as company,
        case
            when is_submitted then 'Chose a plan'
            when enrollment_status in ('Waived Election', 'Coverage Waived') then 'Said no'
            when enrollment_status = 'Deadline Passed' then 'Missed the deadline'
            when enrollment_status = 'Cancelled' then 'Invitation cancelled'  -- they left the company before they answered
            else 'Still deciding'
        end as outcome,
        case
            when not is_submitted then null
            when enrollment_status in ('Election Submitted', 'Enrollment in Progress') then 'Waiting for the insurer'
            when enrollment_status = 'Enrollment Confirmed' then 'Confirmed by the insurer'
            when enrollment_status = 'Coverage Active' then 'Covered now'
            when enrollment_status = 'Coverage Ended' then 'Coverage ended'
            when enrollment_status = 'Cancelled' then 'Cancelled before it started'
            else 'Unknown'  -- the application got a new state
        end as progress,
        date_add('day', days_until_decision, window_opened_on) as decided_on,
        coverage_start,
        coverage_end,
        is_submitted,
        {{ is_real_coverage('enrollment_status') }} as is_real_coverage,
        is_covered_today,
        people_covered,
        case
            when metal_level = 'Expanded Bronze' then 'Bronze'
            when metal_level in ('Catastrophic', 'Bronze', 'Silver', 'Gold', 'Platinum') then metal_level
            else 'Other plan'  -- a plan somebody already had and only told us about
        end as plan_level,
        coalesce(carrier_name, 'Unknown') as insurer,
        employer_monthly_contribution,
        employee_monthly_contribution,
        chose_a_recommended_plan,
        rank_of_chosen_plan,
        plans_compared,
        was_plan_corrected,
        was_plan_withdrawn
    from {{ ref('mrt_main_enrollment_report') }}
    where plan_year is not null  -- a start date that nobody can read has no year to count in: assert_dates_can_be_read names it
),

people as (
    -- One answer per employee and plan year. After a marriage or a birth somebody is asked again in the same year. They
    -- would be counted twice, or as "missed the deadline" while the plan they chose before simply goes on.
    select *
    from (
        select
            *,
            row_number() over (
                partition by employee_id, plan_year
                order by
                    array_position(array['Chose a plan', 'Still deciding', 'Said no', 'Missed the deadline', 'Invitation cancelled'], outcome),
                    if(progress = 'Cancelled before it started', 1, 0),  -- a plan that counts goes before a cancelled one
                    coverage_start desc,
                    onboarding_period_id
            ) as answer_order
        from enrollments
    )
    where answer_order = 1
),

allowances as (
    select
        plan_year,
        month,
        employer_name as company,
        state,
        case affordability
            when 'Affordable' then 'Enough'
            when 'Not affordable' then 'Too low'
            when 'No allowance for this class' then 'No allowance'
            when 'No silver plan at this address' then 'No plan nearby'
            when 'No percentage yet' then 'No percentage yet'
            when 'Incomplete record' then 'Incomplete record'
        end as answer,
        allowance_missing,
        can_be_fined
    from {{ ref('mrt_affordability_report') }}
),

months as (
    select cast(month as date) as month
    from unnest(sequence(date '{{ var("first_month") }}', {{ last_month() }}, interval '1' month)) as t (month)
),

covered_today as (
    -- Nobody can be insured twice on one day. When a plan wasn't ended, the one that started last counts, and the test
    -- assert_nobody_has_two_plans names it.
    select *
    from (
        select
            *,
            row_number() over (partition by employee_id order by coverage_start desc, onboarding_period_id) as plan_order
        from enrollments
        where is_covered_today
    )
    where plan_order = 1
),

figures as (
    -- Who has health insurance
    select 'covered_today' as topic, plan_year, cast(null as date) as day, company, 'Employees' as item, count(*) as value
    from covered_today
    group by plan_year, company

    union all
    select 'covered_today', plan_year, null, company, 'People', sum(people_covered)
    from covered_today
    group by plan_year, company

    union all
    select 'covered_by_month', year(m.month), m.month, e.company, 'Employees', count(distinct e.employee_id)
    from enrollments as e
    join months as m
        on m.month between e.coverage_start and e.coverage_end
    where e.is_real_coverage
    group by m.month, e.company

    -- How the yearly choice went
    union all
    select 'enrollment', plan_year, null, company, outcome, count(*)
    from people
    group by plan_year, company, outcome

    union all
    select 'decided', plan_year, decided_on, company, outcome, count(*)
    from people
    where decided_on is not null
    group by plan_year, decided_on, company, outcome

    union all
    select 'progress', plan_year, null, company, progress, count(*)
    from people
    where progress is not null
    group by plan_year, company, progress

    -- What people chose
    union all
    select
        'advice', plan_year, null, company,
        case coalesce(rank_of_chosen_plan, 0)
            when 1 then 'Our first pick'
            when 2 then 'Our second pick'
            when 3 then 'Our third pick'
            when 4 then 'Our fourth pick'
            when 5 then 'Our fifth pick'
            else 'Another plan'
        end,
        count(*)
    from people
    where chose_a_recommended_plan is not null
    group by plan_year, company, coalesce(rank_of_chosen_plan, 0)

    union all
    select 'plan_level', plan_year, null, company, plan_level, count(*)
    from people
    where is_submitted
    group by plan_year, company, plan_level

    union all
    select 'insurer', plan_year, null, company, insurer, count(*)
    from people
    where is_submitted
    group by plan_year, company, insurer

    -- What it costs per month
    union all
    select 'company_pays', plan_year, null, company, plan_level, sum(employer_monthly_contribution)
    from people
    where is_submitted
    group by plan_year, company, plan_level

    union all
    select 'employee_pays', plan_year, null, company, plan_level, sum(employee_monthly_contribution)
    from people
    where is_submitted
    group by plan_year, company, plan_level

    -- Who needs a call, because the insurer changed something after the choice
    union all
    select
        'needs_a_call', plan_year, null, company,
        case when was_plan_withdrawn then 'Plan no longer sold' else 'Costs of the plan changed' end,
        count(*)
    from people
    where (was_plan_withdrawn or was_plan_corrected)
      and progress not in ('Coverage ended', 'Cancelled before it started')
    group by plan_year, company, was_plan_withdrawn

    -- What there is to choose from
    union all
    select 'plans_compared', plan_year, null, null, 'Per household', avg(plans_compared)
    from enrollments
    where plans_compared is not null
    group by plan_year

    union all
    select 'plans_on_sale', plan_year, null, null, issuer_name, count(*)
    from {{ ref('stg_medical_plans') }}
    where is_available
    group by plan_year, issuer_name

    -- Is the allowance high enough by law?
    union all
    select 'allowance', plan_year, month, company, answer, count(*)
    from allowances
    group by plan_year, month, company, answer

    union all
    select 'allowance_missing', plan_year, month, company, 'Per month', sum(allowance_missing)
    from allowances
    where answer = 'Too low'
    group by plan_year, month, company

    -- Only for these can the company be fined: full-time, at a large employer
    union all
    select 'allowance_fine', plan_year, month, company, answer, count(*)
    from allowances
    where can_be_fined
    group by plan_year, month, company, answer

    union all
    select 'allowance_state', plan_year, month, state, answer, count(*)
    from allowances
    group by plan_year, month, state, answer

    -- The most that basic insurance may cost, in percent of somebody's pay
    union all
    select 'allowance_limit', plan_year, null, null, 'Percent of pay', percent_of_income
    from {{ ref('affordability_threshold_by_year') }}
)

select
    topic,
    plan_year,
    day,
    company,
    item,
    -- The order in which a person would tell it, so that charts and tables don't sort by the alphabet.
    coalesce(
        array_position(
            array[
                'Chose a plan', 'Said no', 'Still deciding', 'Missed the deadline', 'Invitation cancelled',
                'Waiting for the insurer', 'Confirmed by the insurer', 'Covered now', 'Coverage ended', 'Cancelled before it started', 'Unknown',
                'Our first pick', 'Our second pick', 'Our third pick', 'Our fourth pick', 'Our fifth pick', 'Another plan',
                'Catastrophic', 'Bronze', 'Silver', 'Gold', 'Platinum', 'Other plan',
                'Enough', 'Too low', 'No allowance', 'No plan nearby', 'No percentage yet', 'Incomplete record'
            ],
            item
        ),
        0
    ) as sort_order,
    cast(value as double) as value
from figures
