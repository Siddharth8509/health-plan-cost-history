-- The snapshot is the only place that knows what a plan looked like before the vendor corrected it. If its history gets
-- lost, nothing breaks: "The costs of your plan changed" just disappears from the report. So we compare it with the raw
-- deliveries, version by version. One forgotten version can happen, when two deliveries arrive between two builds. More
-- means that the history is gone.
{{ config(warn_if='>0', error_if='>10') }}
select
    plan_id,
    plan_year,
    version_from
from {{ ref('int_forgotten_plan_versions') }}
