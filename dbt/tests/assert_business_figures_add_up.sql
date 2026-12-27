-- A dashboard that forgets somebody, or counts them twice, is worse than none: every employee is in a total once per
-- plan year, and every month of an employee once.
with chosen as (
    select count(distinct (employee_id, plan_year)) as people
    from {{ ref('mrt_main_enrollment_report') }}
    where is_submitted and plan_year is not null
),

expected as (
    select 'enrollment' as topic, count(distinct (employee_id, plan_year)) as value
    from {{ ref('mrt_main_enrollment_report') }}
    where plan_year is not null
    union all
    -- Everybody who chose a plan is somewhere on the way to the insurance. A status without a place would be missing here.
    select t.topic, chosen.people from chosen cross join (values 'progress', 'plan_level', 'insurer') as t (topic)
    union all
    select 'covered_today', count(distinct employee_id) from {{ ref('mrt_main_enrollment_report') }} where is_covered_today and plan_year is not null
    union all
    select 'allowance', count(*) from {{ ref('mrt_affordability_report') }}
    union all
    select 'allowance_fine', count_if(can_be_fined) from {{ ref('mrt_affordability_report') }}
    union all
    select 'allowance_state', count(*) from {{ ref('mrt_affordability_report') }}
),

actual as (
    select
        topic,
        sum(value) as value
    from {{ ref('mrt_business_figures') }}
    where item <> 'People'  -- covered_today also counts the families
    group by topic
)

select
    expected.topic,
    expected.value as expected,
    actual.value as actual
from expected
left join actual
    on actual.topic = expected.topic
where coalesce(actual.value, 0) <> expected.value  -- no row is right when nobody has to be counted
