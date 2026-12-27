-- One version of a plan ends where the next one starts. Otherwise the report could find two deductibles for one day.
select *
from (
    select
        plan_id,
        plan_year,
        dbt_valid_to,
        lead(dbt_valid_from) over (partition by plan_id, plan_year order by dbt_valid_from) as next_from
    from {{ ref('snp_medical_plans') }}
)
where next_from is not null
  and (dbt_valid_to is null or dbt_valid_to > next_from)
