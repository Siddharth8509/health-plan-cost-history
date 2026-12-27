-- The report joins ten tables. None of those joins may lose or double an enrollment of a real employer.
with expected as (
    select count(*) as n
    from {{ ref('stg_onboarding_period') }}
    where employer_id in (select employer_id from {{ ref('int_employers') }})
),

actual as (
    select count(*) as n from {{ ref('mrt_main_enrollment_report') }}
)

select expected.n as expected, actual.n as actual
from expected
cross join actual
where expected.n <> actual.n
