-- Which code made this number? The version that is built into the image of the job. Rows from before this change have none.
ALTER TABLE job_run ADD COLUMN IF NOT EXISTS code_version text;
ALTER TABLE dbt_result ADD COLUMN IF NOT EXISTS code_version text;
