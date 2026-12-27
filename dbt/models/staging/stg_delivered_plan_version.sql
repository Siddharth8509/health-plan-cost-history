-- Every version of every plan that the vendor ever delivered. Bronze has them all, also those nobody has checked yet. A plan
-- that didn't change comes again with every delivery, so a version can have more than one row.
select
    id as plan_id,
    year as plan_year,
    cast(try(from_iso8601_timestamp(updated_at)) as timestamp(6) with time zone) as version_from,
    level is not null and individual_medical_deductible is not null and individual_medical_moop is not null as is_complete,
    _loaded_at as loaded_at,
    -- When the next delivery for the same state and year came. Empty for the last one.
    min(_loaded_at) over (
        partition by state, year
        order by _batch_id
        range between 1 following and unbounded following
    ) as replaced_at
from {{ source('bronze', 'cdc_plans') }}
