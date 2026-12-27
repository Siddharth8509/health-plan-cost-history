# Plan catalogue: three tables that a plan search needs

| Table | One row per | Question it answers |
|---|---|---|
| `gold.medical_plans` | plan and year | What is this plan? |
| `gold.plan_benefits_standardized` | plan and year | How good is its coverage, compared with others in the state? |
| `gold.plan_pricing_zip` | plan, year, ZIP code, county and age | What does it cost here, at this age? |

## The coverage score

A single number that says how generous a plan is. **Higher is better, 0 is the average plan of the state and year.**

1. Take eight properties: network type, deductible, yearly maximum, and the copay for a doctor, a specialist and three kinds of drugs.
2. Express each as its distance from the state's average, in standard deviations. Then a deductible in thousands of dollars and a copay in tens
   can be added up.
3. Add them up with weights: the deductible counts most, then the yearly maximum, then the network.
4. High values mean a lean plan, so the sign is turned around, and the result is scaled the same way once more.

The weights, the number for each kind of network and the full prices are in `score.csv`, with a word about each. The job stops at a line that is missing, there
twice, or no sensible number (`score.py`).

A benefit without a copay from day one counts as its full price. One with a price of its own for the first visits counts as that price for all of them: a
limit, explained in the [SPEC of the recommendations](../recommendations/SPEC.md#what-this-is-not). A withdrawn plan gets a score, but doesn't influence the average.

Because the score is relative, **a correction to one plan changes the score of every plan in that state a little**. The correction of June 2026
concerned 22 plans in four states, and changed all 600 rows of that year here.

## When it changes

After a new delivery, and after a change in `score.csv`: then every plan gets a new score. The job recognises that by a checksum of the file. It runs in `dag_plan_feed`, as the last step: after the check on the cleaned plans, and after the expected cost. Only deliveries that passed the check count
(`checked_batch` in `src/sources/plan_feed/current.py`). If somebody starts this job by hand while the check fails, it stops with a message and
changes nothing.
