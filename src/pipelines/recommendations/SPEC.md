# Recommendations: five plans per enrollment, and why

**Result:** `gold.plan_recommendations`, five rows per enrollment, copied to `serving.plan_recommendations` in the application's database.

## Who gets a list

Every enrollment (`onboarding_period`) of type `SHOPPING`: the employee chooses a plan on the open market and the employer pays an
allowance. Employees with a group plan have nothing to choose from here.

If HR deletes an enrollment, its list goes away on the next run. If more than 30% of the enrollments of a plan year are gone at once, the job stops
instead: that is a mistake in the data much more often than a decision. See [Losing many lists at once](#losing-many-lists-at-once).

**A date that nobody can read stops only that enrollment.** The dates in the HR database are text. If the planned start, the last day of the window (as long as
nobody has decided) or a birth date isn't a date such as 2026-10-01, we don't guess. The enrollment keeps the list that it has, or gets none, and everybody else
goes on.

Such an enrollment, and one for which no plan is sold at the address, is written to `ops.rejected_rows`: once, and again only after it was solved in between or when
the reason changes. The job runs every hour, and the same person every time would look like many. Which ones are known is in `ops.platform_state`,
`enrollments_without_new_list`.

## When coverage starts

On the day that HR planned (`effective_from`), or later: **coverage starts on the first of a month after the choice.** If somebody decides on 29 October
and the planned start was 1 October, the application moves the start to 1 November in that moment. A list that waits for the planned day would be wrong
until then: another age, so another price.

So as long as nobody has decided and the window is open, the list uses the later one of `effective_from` and the first day of the next month. "Next" counts from
today where the employers are, and on the first of a month it is the month after. After the decision, or when the window has closed, `effective_from` counts as it is.

A start never moves into the next year, because an enrollment is for one plan year. The application takes no choice any more when only January is left. So 1
December is the last start that a list uses, and during December it stays as it is. A plan for the new year belongs to another enrollment.

## Which plans take part

A plan takes part for a household if it

1. has a price for the household's ZIP code **and** county, for the year in which coverage starts, and for **everybody** who has to be
   charged. With one price missing the plan would look cheaper than it is;
2. was on sale on the day of the choice (`available_from`, `available_to`). For an open enrollment that is today, and after the window has
   closed it is the last day of the window;
3. isn't a catastrophic plan, unless everybody in the household is under 30. That is the law.

## What it costs

| Measure | Calculation |
|---|---|
| Premium | The price for each person's age, added up. Age on the first day of coverage |
| Children | Of the children under 21, only the three oldest are charged: a federal rule. Parents are always charged, also when they are under 21 |
| Tobacco | Who smokes and is 21 or older pays the insurer's tobacco price. If the insurer has none, the normal price |
| Premium after allowance | Premium minus the employer's allowance, never below zero |
| Expected yearly cost | 12 × premium after allowance + expected cost of care (`expected_oop`) |
| Cost of a bad year | Expected yearly cost + risk |
| Coverage score | How generous the plan is, compared with the other plans in the state. From `gold.plan_benefits_standardized` |

## How plans are ranked

Each measure is turned into points from 0 to 1: **1 is the best plan for this household, 0 the worst**. Points compare places, not dollars, so one
extremely expensive plan can't squeeze all the others together.

The total is a weighted average. The weights depend on what the employee answered to "how do you feel about financial risk?"
(`weights.csv`):

| Answer | Premium | Expected yearly cost | Bad year | Coverage |
|---|---|---|---|---|
| LOW: no surprises, please | 0.10 | 0.35 | 0.35 | 0.20 |
| MEDIUM, or no answer | 0.20 | 0.45 | 0.20 | 0.15 |
| HIGH: I'll take the chance | 0.35 | 0.45 | 0.10 | 0.10 |

The five highest totals are kept. A tie goes to the lower expected yearly cost, and then to the plan id, so the same input always gives
the same list.

## The label

| Label | When |
|---|---|
| Balanced fit | Best plan of all on two or more measures |
| Lowest premium, Lowest yearly cost, Safest in a bad year, Best coverage | Best of all on exactly that one |
| Strong all-rounder | Best on none, but in the better half on **all four**: at least 0.5 points each |
| Among the five best | None of the above. The total is high enough for the list, but the plan is weak on at least one measure |

"Best" means of **all** plans the household could buy, not of the five.

## Frozen lists

A list stops changing at the moment of decision: when the employee submits or waives, or when the window closes. If a price is
corrected in June, the list from March stays as it was. Otherwise it would look as if somebody had ignored our advice. `is_frozen` and
`decided_at` say so. `decided_at` and `choice_date` are empty as long as the enrollment is open: then the plans of today count.

**A window "until 15 December" closes at midnight after that day where the employers are** (`BUSINESS_TIME_ZONE`), not at midnight in UTC, which is
six in the evening there. For the same reason a choice made on Tuesday evening counts as Tuesday (`choice_date`).

**Not every frozen list was seen.** For somebody who had decided before we made a list, it is made afterwards, with the plans on sale that day at the prices we know now. That
goes for the people from before the first load, and for who enrolls and decides between two runs. Then it is what we would have advised. The platform
doesn't note the difference, so a report on "did people follow our advice?" can't leave these people out.

If HR gives somebody more time after all, the list becomes an open one again and is calculated with today's plans.

`--as-of 2026-05-31` calculates as if it were the end of that day in UTC. That is how the history load builds lists for people who chose months ago. A
list that is frozen by now is never replaced by such an older view.

## When it runs

`dag_recommendations` runs whenever HR data or plans changed, and once a day just after midnight where the employers are. The daily run matters: **time passes
without any change in the data**. Windows close, and lists have to freeze.

It never reads the vendor's cleaned files, only the gold tables. Those are only written after the delivery passed its checks. So while a bad delivery waits
for somebody, changes in HR are still ranked, with the last good plans and prices.

**It waits while the costs and the plans are from different deliveries.** The expected costs are written before the plans and prices. If the job for those fails, the
ranking is skipped, with a message in the run log, until it has succeeded. Until then the lists stay as they are.

## Publishing

`job_publish_recommendations.py` makes the application's table equal to `gold.plan_recommendations`. It writes only the rows that differ, all in one
transaction. So the application sees the old lists or the new ones, never something in between, and a run in which no list changed writes 0 rows. The
application can go on reading meanwhile. Only a second publication has to wait until the first is finished.

It refuses if there is nothing to publish, or if a year with ten people or more online is missing or would shrink by more than 30%. It counts rows, so
ten people are 50.

## Losing many lists at once

Two jobs stop for that: the one that makes the lists, and the one that publishes them. Both look at every plan year by itself (`losses.py`).

- **With fewer than ten people in a year the rule doesn't count.** The first person for a new year may leave again. That is 100% of the year, and no reason to stop
  the lists of everybody else.
- **A person can accept the loss of a year, with their name.** It is the same yes as for a vendor's delivery, and is kept in the same place. It counts for
  both jobs, for that year only, and for a loss of that size: a yes to 4 of 10 lists is no yes to all 10 (5 points more are fine, because HR data goes on
  changing). It is over as soon as the lists are published, or when a run finds that nothing is lost any more. The message of the job shows the command.
- **Nobody can accept that there is nothing to publish.** An empty table is worse for the application than one from yesterday.

## What this is not

**The coverage score knows one price per kind of visit.** 135 of the 1,200 plans say something like "first 3 visits $25, then the full price until the deductible is met". The
score counts that as $25. That fits the average person, who sees a family doctor 2.5 times a year (`assumptions.csv`), and is too friendly for who goes
there often. The expected yearly cost does count every visit at its own price, and weighs more in every ranking.

It is a sorted list with reasons, not a promise. The usage numbers behind the expected cost are averages and invented for this project.
Health data is not used beyond the care level that people choose themselves.
