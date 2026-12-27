-- The page Allowances shows next month. Without a row for it, it would say that nobody's allowance is too low. That happens
-- when no company has entered its enrollment round for the new year yet. The other months are still right, so this warns.
{{ config(severity='warn') }}
select {{ last_month() }} as missing_month
where not exists (select 1 from {{ ref('mrt_affordability_report') }} where month = {{ last_month() }})
