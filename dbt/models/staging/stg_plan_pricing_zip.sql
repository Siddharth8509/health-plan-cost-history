-- 6.6 million prices. The columns are passed on untouched, so that Trino can skip files by address.
select
    plan_id,
    plan_year,
    state_code,
    zip_code,
    fips_code,
    county_name,
    rating_area,
    age,
    base_premium
from {{ source('gold', 'plan_pricing_zip') }}
