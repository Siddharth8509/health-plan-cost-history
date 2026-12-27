-- For every plan the newest version in the snapshot says the same as our catalogue, if the vendor's date is the same. It
-- doesn't when we have repaired how we read a deductible, and the snapshot kept the wrong one (macro repair_open_version).
select
    p.plan_id,
    p.plan_year,
    p.deductible,
    s.medical_deductible_individual as deductible_in_snapshot,
    p.max_out_of_pocket,
    s.medical_maximum_out_of_pocket_individual as max_out_of_pocket_in_snapshot
from {{ ref('stg_medical_plans') }} as p
join {{ ref('snp_medical_plans') }} as s
    on s.plan_id = p.plan_id
   and s.plan_year = p.plan_year
   and s.dbt_valid_to is null
   and s.vendor_updated_at = p.vendor_updated_at
where p.written_at < current_timestamp - interval '1' hour  -- the catalogue can change while dbt is running
  and (p.deductible is distinct from s.medical_deductible_individual
       or p.max_out_of_pocket is distinct from s.medical_maximum_out_of_pocket_individual)
