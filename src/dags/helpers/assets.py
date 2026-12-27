"""Names of the data sets that start other DAGs when they change."""

from __future__ import annotations

from airflow.sdk import Asset

HR_GOLD = Asset("lakehouse/gold/hr")
PLAN_GOLD = Asset("lakehouse/gold/plans")
RECOMMENDATIONS = Asset("lakehouse/gold/plan_recommendations")
