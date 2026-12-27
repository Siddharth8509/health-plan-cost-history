-- Every version of every employee, with only the columns the reports look back at.
select
    id as employee_id,
    class as employee_class,
    employment_type,
    wage_type,
    salary,
    state,
    {{ five_character_code('zip_code') }} as zip_code,
    {{ five_character_code('fips_code') }} as fips_code,
    _valid_from as valid_from,
    _valid_to as valid_to,
    _change_seq as change_seq
from {{ source('silver', 'employee') }}
