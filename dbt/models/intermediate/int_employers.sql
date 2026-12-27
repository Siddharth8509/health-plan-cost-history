-- One row per employer that belongs in a report, with its industry.
-- Left out: prospects, and test companies. The application marks those itself, but somebody forgets it now and
-- then, so the list `demo_employers` is used as well.
select
    e.employer_id,
    e.employer_name,
    e.employer_state,
    e.is_applicable_large_employer,
    coalesce(industry.industry, 'Unknown') as industry,
    coalesce(sector.industry, 'Unknown') as sector
from {{ ref('stg_employer') }} as e
left join {{ ref('naics_code_to_industry') }} as industry
    on industry.naics_code = e.naics_code
-- A sector is two digits, or a range such as 31-33 (Manufacturing).
left join {{ ref('naics_code_to_industry') }} as sector
    on regexp_like(sector.naics_code, '^\d\d(-\d\d)?$')
   and substr(e.naics_code, 1, 2) between substr(sector.naics_code, 1, 2) and substr(sector.naics_code, -2)
where not e.is_demo
  and e.signup_status <> 'PROSPECT'
  and lower(e.employer_name) not in (select lower(employer_name) from {{ ref('demo_employers') }})
