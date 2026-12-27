select
    onboarding_period_id,
    rank as recommendation_rank,
    plan_id,
    plan_year,
    label,
    monthly_premium,
    monthly_premium_after_allowance,
    expected_yearly_cost,
    bad_year_cost,
    coverage_score,
    total_score,
    plans_compared
from {{ source('gold', 'plan_recommendations') }}
