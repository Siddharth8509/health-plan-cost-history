-- Every version of every allowance: what the employer pays per class, age and family.
select
    id as allowance_model_item_id,
    allowance_model_id,
    class as employee_class,
    family_unit,
    age_from,
    age_to,
    stipend as monthly_allowance,
    _valid_from as valid_from,
    _valid_to as valid_to,
    _change_seq as change_seq
from {{ source('silver', 'allowance_model_item') }}
