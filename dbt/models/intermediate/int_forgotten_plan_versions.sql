-- One row per version of a plan that people could see, but that the snapshot doesn't know. Should be empty: the test
-- assert_corrections_are_remembered looks at it. A model and not only a test, so that a unit test can prove the rules.
with shown as (
    -- What nobody has seen can't be forgotten: a delivery that still waits for its check, or that was refused and then
    -- replaced by a better one. The catalogue was never updated between that delivery and the next.
    select distinct
        d.plan_id,
        d.plan_year,
        d.version_from
    from {{ ref('stg_delivered_plan_version') }} as d
    join {{ ref('stg_catalogue_update') }} as u
        -- The catalogue can change while dbt is running, after the snapshot has looked. The next run checks those.
        on (u.updated_at > d.loaded_at
            and u.updated_at < least(coalesce(d.replaced_at, current_timestamp), current_timestamp - interval '1' hour))
        -- Older than the run log: nobody can tell any more, and nearly every delivery is accepted.
        or d.loaded_at < u.log_begins_at
    where d.is_complete  -- our own jobs refuse a plan without metal level or limits (job_silver_plans.py)
)

select
    d.plan_id,
    d.plan_year,
    d.version_from
from shown as d
join {{ ref('stg_medical_plans') }} as p  -- some plans never get into it, for example those that are only for children
    on p.plan_id = d.plan_id
   and p.plan_year = d.plan_year
left join {{ ref('snp_medical_plans') }} as s
    on s.plan_id = d.plan_id
   and s.plan_year = d.plan_year
   and s.dbt_valid_from = d.version_from
where s.plan_id is null
