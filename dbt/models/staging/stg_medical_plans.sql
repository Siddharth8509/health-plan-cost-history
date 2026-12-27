select
    plan_id,
    plan_year,
    state_code,
    plan_name,
    issuer_name,
    metal_level,
    network_type,
    hsa_eligible,
    on_market as is_sold_on_exchange,
    off_market as is_sold_off_exchange,
    medical_deductible_individual as deductible,
    medical_maximum_out_of_pocket_individual as max_out_of_pocket,
    available_from,
    available_to,
    is_available,
    vendor_updated_at,
    _updated_at as written_at
from {{ source('gold', 'medical_plans') }}
