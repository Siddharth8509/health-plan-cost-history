-- The IRS publishes the share of income that insurance may cost every summer, for the next year. Somebody has to add it to
-- the seed affordability_threshold_by_year. This reminds them from 1 October. Without it, the months of that year say
-- "No percentage yet", and all other months stay right.
{{ config(severity='warn') }}
select y.plan_year as missing_plan_year
from unnest(sequence(
    year(date '{{ var("first_month") }}'),
    year({{ today() }}) + if(month({{ today() }}) >= 10, 1, 0)
)) as y (plan_year)
left join {{ ref('affordability_threshold_by_year') }} as t
    on t.plan_year = y.plan_year
where t.percent_of_income is null
