-- Every employee with the last thing we know about them. Deleted ones stay, see stg_employer.
select
    id as employee_id,
    employer_id,
    id_from_employer as employee_number,
    first_name,
    last_name,
    email,
    class as employee_class,
    employment_type,
    wage_type,
    state,
    {{ to_date('date_of_birth') }} as date_of_birth,
    {{ to_date('hire_date') }} as hire_date,
    {{ to_date('termination_date') }} as termination_date,
    {{ to_date('eligible_from') }} as eligible_from,
    {{ to_date('eligible_until') }} as eligible_until,
    deleted_at
from {{ last_known(source('silver', 'employee')) }}
