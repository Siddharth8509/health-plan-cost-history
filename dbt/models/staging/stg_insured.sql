-- The household as it was when the enrollment started. Later moves don't change it.
select
    id as insured_id,
    period_id as onboarding_period_id,
    employee_id,
    type as member_type,
    subtype as member_subtype,
    {{ to_date('date_of_birth') }} as date_of_birth,
    state,
    {{ five_character_code('zip_code') }} as zip_code,
    {{ five_character_code('fips_code') }} as fips_code,
    rating_area,
    employment_type,
    anticipated_care_level
from {{ source('gold', 'insured') }}
