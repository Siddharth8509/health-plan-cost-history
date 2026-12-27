-- The page Updates adds up all steps of a run, and every run that ends looks for its own steps.
CREATE INDEX IF NOT EXISTS job_run_airflow_run ON job_run (airflow_run_id);
