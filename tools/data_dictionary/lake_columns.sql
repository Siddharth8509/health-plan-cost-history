-- The columns of the tables that Spark and dbt create, for lake_columns.tsv. How to run it: tools/data_dictionary/__main__.py.
-- No double quotes in this file. Windows PowerShell loses them on the way.
SELECT table_schema, table_name, column_name, data_type
FROM lakehouse.information_schema.columns
WHERE (table_schema = 'silver' AND table_name IN ('dim_plans', 'plan_benefit_design', 'plan_pricing_detailed'))
   OR (table_schema = 'gold' AND table_name IN ('medical_plans', 'plan_benefits_standardized', 'plan_pricing_zip', 'expected_oop', 'plan_recommendations'))
   OR (table_schema = 'reports' AND table_name LIKE 'mrt%')
ORDER BY 1, 2, ordinal_position
