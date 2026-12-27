"""What people read in the Airflow screen, instead of the technical names in the code.

The pipelines have the same names on the dashboards, see docker/platform-db/sql/dashboards.sql. A test compares the two.
"""

from __future__ import annotations

PIPELINES = {
    "dag_hr_history": "HR data",
    "dag_plan_feed": "Health plans and prices",
    "dag_recommendations": "Plan recommendations",
    "dag_dbt_reports": "Reports",
    "dag_data_quality": "Accuracy check",
    "dag_iceberg_maintenance": "Weekly clean-up",
    "dag_load_history": "First load",
}
STEPS = {
    "history_is_loaded": "Is the first load finished?",
    "announce": "Tell the others that something changed",
    "stop_if_check_failed": "Did the last check go well?",
    # HR data
    "bronze_hr": "Keep a raw copy of the changes",
    "silver_hr_scd2": "Add the changes to the history",
    "check_scd2": "Check that the history has no gaps",
    "gold_hr": "Update the current data",
    # Health plans and prices
    "bronze_plan_feed": "Keep a raw copy of the files",
    "silver_plans": "Clean the plans",
    "silver_benefit_design": "Clean what each plan pays for",
    "silver_plan_pricing": "Clean the prices",
    "check_plan_counts": "Check that no plans went missing",
    "gold_expected_oop": "Work out what care will cost people",
    "gold_plan_catalogue": "Update the plans on sale",
    # Plan recommendations
    "gold_plan_recommendations": "Find the five best plans per household",
    "publish_recommendations": "Send the lists to the HR system",
    # Reports
    "freshness": "Check that the input is fresh",
    "build": "Build and test the reports",
    # Accuracy check and clean-up
    "refresh_hr_gold": "Update the HR data first",
    "compare_with_source": "Compare every record with the HR system",
    "maintain_tables": "Remove old copies and join small files",
    # First load, in the order of the calendar
    "files_are_in_place": "Are the files in place?",
    "vendor_october_2025": "Plans for 2026, delivered in October 2025",
    "snapshot_october_2025": "Remember these plans",
    "hr_until_may_2026": "HR changes until May 2026",
    "recommend_may_2026": "Recommendations as of May 2026",
    "vendor_june_2026": "Corrected plans, delivered in June 2026",
    "snapshot_june_2026": "Remember what was corrected",
    "recommend_june_2026": "Recommendations as of June 2026",
    "hr_until_october_2026": "HR changes until October 2026",
    "recommend_october_2026": "Recommendations as of October 2026",
    "vendor_october_2026": "Plans for 2027, delivered in October 2026",
    "snapshot_october_2026": "Remember the new plans",
    "hr_until_today": "HR changes until today",
    "recommend_today": "Recommendations as of today",
    "switch_on_scheduled_dags": "Switch on the regular updates",
}
