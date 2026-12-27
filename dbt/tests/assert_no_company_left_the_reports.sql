-- A company that gets the mark "test company", or goes back to being a prospect, disappears from both reports with its whole
-- past. That is right when the mark was forgotten before, and very wrong when somebody clicked on the wrong company.
-- This names it for thirty days.
{{ config(severity='warn') }}
select
    id as employer_id,
    max(_valid_from) as left_at
from {{ source('silver', 'employer') }}
group by id
having max_by(is_demo or signup_status = 'PROSPECT', _change_seq)
   and bool_or(not is_demo and signup_status = 'ACTIVE')
   and max(_valid_from) > current_timestamp - interval '30' day
