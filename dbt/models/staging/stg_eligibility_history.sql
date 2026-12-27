-- Earlier periods in which somebody could get an allowance. The application moves a period here when it hires them again.
select
    id as eligibility_period_id,
    employee_id,
    employer_id,
    {{ to_date('eligible_from') }} as eligible_from,
    {{ to_date('eligible_until') }} as eligible_until,
    deleted_at
from {{ last_known(source('silver', 'eligibility_history')) }}
