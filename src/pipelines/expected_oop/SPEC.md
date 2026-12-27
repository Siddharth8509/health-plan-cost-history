# Expected cost: what a household pays itself in a year

A cheap plan is not cheap for somebody who sees a doctor every week. So for every plan, and for every kind of household,
we calculate what the household can expect to pay on top of the premium.

**Result:** `gold.expected_oop`, one row per plan, year and kind of household: `medical_expenses` (expected cost) and `risk`
(how much more it would be if everybody needed the most care). Always 209 rows per plan.

## What goes in

| Input | From |
|---|---|
| Deductible and yearly maximum, for one person and for a family | `silver.dim_plans` |
| What the member pays per service, inside the network | `silver.plan_benefit_design` |
| How often a person uses each of 16 services, and what it costs without insurance | `assumptions.csv` |

People say in the application how much care they expect: essential, moderate, above average or extensive. `assumptions.csv` turns
that into visits per year. **These numbers are invented for this project**, in a realistic order of size. Whoever uses this for real
decisions has to replace them with claims data.

## Kinds of household

Only the number of people per care level matters, not who they are. One to six people over four levels gives 209
combinations. The result stays this size with ten employees or ten million. In a larger household, the six who need
the most care count.

## The calculation

Think of a year as a queue of bills. For each service, in order:

1. **Uses** = people × visits per person. Half visits are fine: this is an average.
2. **A few first visits may have a price of their own** ("first 3 visits $25"). They don't touch the deductible.
3. **Copay from day one?** Then the member pays the copay, and the deductible isn't touched.
4. **Otherwise the member pays the full price until the deductible is used up**, and after that the copay, the percentage, or both.
5. **Nobody pays more for one visit than it costs.**
6. **Nobody pays more than the yearly maximum** for services that the plan covers.
7. **Not covered:** the full price, on top of everything, and it doesn't count towards the maximum.

**Drugs** have a deductible and maximum of their own if the plan says so. Otherwise they share the medical ones.

**One person** uses the individual limits, **two or more** the family limits.

**Limits per person inside a family.** In most plans everybody in a family also has the limits of a single person (`embedded_deductible`).
Then one ill person doesn't have to use up the deductible of the whole family first. So for these plans a family never pays more than its
members would pay if each of them had the plan alone. The expected cost and the bad year both follow this rule. A plan that doesn't say
which kind it is counts as one without limits per person, the dearer assumption.

**Twice, and then the average.** Which bills fall under the deductible depends on the order in which they arrive, and nobody knows
that order. So the year is walked forwards and backwards, and the two results are averaged.

**Risk** = the cost if everybody needed extensive care, minus the expected cost. It is zero for a household that already expects that.

## A worked example

One person, moderate care. Deductible $1,000. Doctor $40 from day one; hospital 20% after the deductible. Suppose one doctor's visit at
$160 and one hospital stay at $5,000, and nothing else:

| Bill | Under the deductible | After it | Pays |
|---|---|---|---|
| Doctor, copay from day one | | $40 | $40 |
| Hospital $5,000 | $1,000 at full price | 20% of $4,000 = $800 | $1,800 |
| **Total** | | | **$1,840** |

With a yearly maximum of $1,500 the total would be $1,500. The tests in `tests/pipelines/expected_oop` contain more examples like this,
each calculated by hand.

Two people with the same plan, whose family limits are twice as high. One needs a doctor once, the other ten times, at $400 a visit, and
the plan pays 80% after the deductible:

| | Under the deductible | After it | Pays |
|---|---|---|---|
| Together, family deductible $2,000 | $2,000 | 20% of $2,400 = $480 | $2,480 |
| Each alone, deductible $1,000 | $400 and $1,000 | 20% of $3,000 = $600 | $2,000 |

With limits per person the family pays $2,000, without them $2,480.

## Known limit: the deductible hardly counts for people who need little care

The calculation uses the **average** number of visits, and the rules it goes through have thresholds. With moderate care the bills of an average
year often stay below the deductible, before a rise as well as after it, and then the rise changes nothing. Real people don't have an average
year: most have a cheap one and a few a very dear one, and a high deductible hurts exactly those few.

Measured with the correction of June 2026, which raised the deductible of 18 plans by $500: for one person with moderate care the expected cost of
10 of them did not change by a cent. For the other 8, all with a deductible of at most $1,250, it rose by $350 to $402. The coverage score does react, because it looks at the deductible itself. Whoever wants to repair this calculates
a whole spread of years (many cheap ones, a few dear ones, each with its chance) instead of one average year. That needs claims data to be better than a guess.

## When it runs

In `dag_plan_feed`, after the check on the cleaned plans and **before** the catalogue, for the states and years with news. So no plan is on sale without
an expected cost. Only deliveries that passed the check count as news. A change in `assumptions.csv` calculates every plan again on the next run: the job keeps a
checksum of the file. A plan year without assumptions stops the job, with a message that says so.

## Speed

All plans and households are one NumPy calculation: about a second for 1,200 plans × 209 households × 16 services × 2 directions.
Reading and writing the tables takes the rest of the time.
