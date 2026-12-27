"""Which jobs make up a pipeline, and in which order. The one place for this.

The scheduled DAGs, the first load and the integration tests all follow these lists. Nothing of Airflow here, so that
everybody can read it.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Job:
    step: str  # what the step is called, see names.py
    file: str  # inside src/
    option: str | None = None  # the option with which the first load stops at a moment in the past
    is_check: bool = False  # the same check on the same data fails again, so it isn't tried twice

    def arguments(self, day: str | None) -> tuple[str, ...]:
        """How the job hears at which day a replay stops. A job without such an option takes what the others left."""
        return (self.option, day) if self.option and day else ()


# Jobs in one stage don't need each other. A stage starts when the whole stage before it has succeeded.
Stages = tuple[tuple[Job, ...], ...]

HR: Stages = (
    (Job("bronze_hr", "sources/hr/job_bronze_hr.py", option="--until"),),
    (Job("silver_hr_scd2", "sources/hr/job_silver_hr_scd2.py"),),
    (Job("check_scd2", "quality/job_check_scd2.py", is_check=True),),
    (Job("gold_hr", "sources/hr/job_gold_hr.py"),),
)

# The check stands before gold: whatever is wrong with a delivery, the plans, prices and costs that people see stay the
# last good ones. The catalogue comes last, so that no plan is on sale before its cost is known.
PLANS: Stages = (
    (Job("bronze_plan_feed", "sources/plan_feed/job_bronze_plan_feed.py", option="--until"),),
    (
        Job("silver_plans", "sources/plan_feed/job_silver_plans.py"),
        Job("silver_benefit_design", "sources/plan_feed/job_silver_benefit_design.py"),
        Job("silver_plan_pricing", "sources/plan_feed/job_silver_plan_pricing.py"),
    ),
    (Job("check_plan_counts", "quality/job_check_plan_counts.py", is_check=True),),
    (Job("gold_expected_oop", "pipelines/expected_oop/job_gold_expected_oop.py"),),
    (Job("gold_plan_catalogue", "pipelines/plan_catalogue/job_gold_plan_catalogue.py"),),
)

# Reads gold only. So a change in the HR data is ranked with the last good catalogue, also while a delivery is refused.
RANKING: Stages = (
    (
        Job("gold_plan_recommendations", "pipelines/recommendations/job_gold_plan_recommendations.py", option="--as-of"),
    ),
)  # fmt: skip
PUBLISHING: Stages = (
    (Job("publish_recommendations", "pipelines/recommendations/job_publish_recommendations.py"),),
)


@dataclass(frozen=True)
class Part:
    """A part of the first load: one pipeline, played up to the end of a day."""

    name: str  # what it is called, see names.py
    stages: Stages
    day: str | None = None  # nothing means: everything up to now


# The first load plays the history in the order in which it happened. The integration tests start their platform with the
# same list: an empty platform is where a job notices that it relied on something another one makes.
FIRST_LOAD = (
    Part("vendor_october_2025", PLANS, "2025-10-15"),
    Part("hr_until_may_2026", HR, "2026-05-31"),
    Part("recommend_may_2026", RANKING, "2026-05-31"),
    # The vendor's corrections. Who still had to choose got the corrected plans, so the lists are made again that day.
    Part("vendor_june_2026", PLANS, "2026-06-01"),
    Part("recommend_june_2026", RANKING, "2026-06-01"),
    Part("hr_until_october_2026", HR, "2026-10-14"),
    Part("recommend_october_2026", RANKING, "2026-10-14"),
    Part("vendor_october_2026", PLANS, "2026-10-15"),
    Part("hr_until_today", HR),
    Part("recommend_today", RANKING + PUBLISHING),
)
