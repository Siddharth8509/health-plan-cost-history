-- Deleted ones stay, see stg_employer.
select
    id as allowance_model_id,
    employer_id,
    year as plan_year,
    deleted_at
from {{ last_known(source('silver', 'allowance_model')) }}
