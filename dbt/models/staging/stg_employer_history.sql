-- Every version of every employer, with only the column the reports look back at.
select
    id as employer_id,
    is_applicable_large_employer,
    _valid_from as valid_from,
    _valid_to as valid_to,
    _change_seq as change_seq
from {{ source('silver', 'employer') }}
