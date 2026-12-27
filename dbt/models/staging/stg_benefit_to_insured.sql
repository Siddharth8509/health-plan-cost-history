select
    benefit_id,
    insured_id
from {{ source('gold', 'benefit_to_insured') }}
