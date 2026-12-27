-- One row per time that our catalogue of plans took over a delivery. That only happens when the delivery passed its check.
-- The run log forgets after half a year, so it also says since when it knows everything.
select
    id as run_id,
    finished_at as updated_at,
    (select min(started_at) from {{ source('run_log', 'job_run') }}) as log_begins_at
from {{ source('run_log', 'job_run') }}
where pipeline = 'plan_feed'
  and layer = 'gold'
  and table_name = 'medical_plans'
  and status = 'success'
