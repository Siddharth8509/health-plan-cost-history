-- Every enrollment round of every employer. Deleted ones stay, see stg_employer.
select
    id as open_enrollment_period_id,
    employer_id,
    {{ to_date('effective_from') }} as effective_from,
    {{ to_date('effective_until') }} as effective_until,
    {{ to_date('onboarding_from') }} as onboarding_from,
    {{ to_date('onboarding_until') }} as onboarding_until,
    deleted_at
from {{ last_known(source('silver', 'open_enrollment_period')) }}
