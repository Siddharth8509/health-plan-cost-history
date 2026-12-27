-- Without a pay, a kind of work, a class, an address or a date of birth, nobody can say whether an allowance is enough.
-- The report says "Incomplete record" then. This names the employees, so that their HR department can fill it in.
{{ config(warn_if='>0', error_if='>' ~ var('too_many_wrong_rows')) }}
select
    employee_id,
    min(month) as first_month,
    max(month) as last_month
from {{ ref('mrt_affordability_report') }}
where affordability = 'Incomplete record'
group by employee_id
