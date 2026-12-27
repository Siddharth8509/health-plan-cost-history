-- Every employer with the last thing we know about it. Deleted ones stay: their months in the reports did happen.
select
    id as employer_id,
    name as employer_name,
    legal_name,
    is_demo,
    signup_status,
    is_applicable_large_employer,
    state as employer_state,
    {{ five_character_code('zip_code') }} as employer_zip_code,
    naics_code,
    estimated_employees,
    deleted_at
from {{ last_known(source('silver', 'employer')) }}
