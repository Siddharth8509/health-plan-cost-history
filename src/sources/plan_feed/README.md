# Pipeline 2, first half: what the vendor sends becomes a priced plan catalogue

A vendor sends nine CSV files per state and plan year. Together they answer: which health plans exist, what do they pay for,
and what do they cost at this address and age?

```text
s3://landing/plan_feed/<delivered>/<year>/<state>/<file>.csv
   │  job_bronze_plan_feed.py      looks at all files of the day first (delivery.py), then closes the previous delivery
   ▼
bronze.cdc_<file>                  nine tables, every delivery, with the period in which it was current
   │  job_silver_plans.py          text becomes amounts and types
   │  job_silver_benefit_design.py 40 free-text benefits per plan become numbers (benefit_text.py)
   │  job_silver_plan_pricing.py   five files joined: price per plan, ZIP code, county and age
   ▼
silver.dim_plans, silver.plan_benefit_design, silver.plan_pricing_detailed
   │  src/quality/job_check_plan_counts.py            did plans or prices disappear? Nothing below changes if so
   │  src/pipelines/expected_oop/                     what will care cost people?
   │  src/pipelines/plan_catalogue/                   last, so that no plan is on sale without a cost
   ▼
gold.expected_oop, gold.medical_plans, gold.plan_benefits_standardized, gold.plan_pricing_zip
```

The order is written down once, in `src/dags/helpers/order.py`.

`dag_plan_feed` looks for new files every night. Usually there are none. Every step still starts, sees that nothing is newer than what it did
last time, and ends without writing. The recommendations are then not started from here.

## Rules

1. **Files are complete.** A new delivery replaces everything the vendor said before about that state and year, and nothing else.
2. **The same file again is skipped**, by its checksum.
3. **An unknown or missing column stops the load.** Somebody has to find out what it means first (`schema.py`).
4. **A withdrawn plan stays**, with the day on which it ended (`available_to`) and the prices and addresses of its last day. People were insured
   with it. That also counts when an insurer leaves a region and all its addresses disappear at the same time.
5. **A price for a plan that isn't in the plans file is refused** and reported. The vendor's files contain a few.
6. **A benefit text we don't understand is marked, never guessed.** The expected cost then assumes the full price.
7. **A ZIP code can lie in two counties with different prices.** So the county (`fips_code`) is part of every key.
8. **Only states with news are built again**, each in one commit. Readers see the old prices until the new ones are complete.
9. **The same line twice counts once. Two different lines about the same thing are both refused** and reported: nobody knows which price is right.

## When a delivery is refused

Because a delivery replaces everything, a file that was cut off looks like plans that were withdrawn. So every delivery is looked at twice.

**Before anything of it is loaded** (`delivery.py`, table `plan_files`, check `delivery_complete`). One bad state refuses the whole day:

| Refused because | Can a person accept it? |
|---|---|
| One of the nine files is missing, has no lines, or has lines with too few or too many values | no |
| New or missing columns | no |
| A number, date or yes/no that can't be read, for example a price of `N/A` or `1,234.50`. The message names the plan and the column | no: it would stop the cleaning for all states, every night |
| A plan on sale has no price where it is sold, or is sold nowhere | no |
| A file that was loaded before now has other content | no: store the correction under a new date |
| The delivery is older than the last one that was loaded | no |
| Its date is later than tomorrow, where the employers are (`BUSINESS_TIME_ZONE`) | no: the year may be wrong. Store it under the right date |
| More than 30% fewer plans, price lines or addresses where plans are sold, or more than 10% fewer addresses with a rating area | yes |
| More than 10% of the addresses where plans are sold have no rating area, so no price | yes |

**After cleaning, before gold is written** (`job_check_plan_counts.py`, check `plan_counts`): more than 30% fewer plans on sale than the last time the
check passed, which a person can accept, or a plan on sale without a price.

Either way the plans, prices, costs and lists that people see stay the last good ones, changes in the HR data are still ranked with them, and `dag_plan_feed` fails
every night until somebody has solved it. It says so at once: neither check is tried again in the same night. After a failed second check, silver holds rows that gold doesn't. That is on purpose: silver
is built again every night until the check passes, so a repair in the code is enough.

`tools/check_delivery.py` uses the same rules before a delivery is stored. It also has the ways out:

```text
tools.check_delivery --stored 2027-03-01 --accept-loss-by "Robin Smith"   it is right that there is less. Counts once, for this delivery
tools.check_delivery --set-aside 2027-03-01                                move the refused files to refused/plan_feed/2027-03-01/
tools.check_delivery --set-aside plan_feed/2027-03-01/2027/AZ/notes.txt    move one file in the wrong place, or all such files in a folder
```

The name, the moment and what was missing stay in `ops.platform_state` and in the details of the check.

## Taking back a delivery that was loaded

`job_take_back.py 2027-12-20`, and then a normal run of `dag_plan_feed`. It is for a delivery under a wrong date, which shuts out every correction because
the newest date wins. A wrong price or plan needs none of this: a corrected delivery under a later date replaces it.

- Only the newest delivery of a state and year can be taken back, and not while a job of this pipeline runs.
- All states and years of that day go together. In bronze their rows disappear, and the versions that they closed are open again. The files move to
  `refused/`, so what we received can still be read.
- Everything after bronze is built again and has to pass the check. If that finds far fewer plans now, a person has to accept it, as always.
- If it breaks off, the same command finishes the work.
- What stays: lists that were frozen in the meantime, the history of plans in the reports (`snp_medical_plans`), and the plans of a state and year of which
  this was the only delivery. Those are replaced when the right delivery is loaded.

## Benefit text

| The vendor writes | Before the deductible is met | After it |
|---|---|---|
| `$40` | $40 | $40 |
| `$40 after deductible` | full price | $40 |
| `30% after deductible` | full price | 30% |
| `30%` | full price: we read it as "after deductible" | 30% |
| `first 3 visit(s) $25 then 30% after deductible` | 3 visits at $25, then full price | 30% |
| `$250 plus 30% after deductible` | full price | $250 and 30% |
| `No Charge` | nothing | nothing |
| `No Charge after deductible` | full price | nothing |
| `Not Covered` | full price, and it doesn't count towards any limit | the same |

A percentage without the words "after deductible" could also count from the first visit. The text doesn't say so, and we take the dearer reading: nobody
is promised too little.

One word that the parser doesn't know makes the whole text "not understood", for example `$300 per day`. Reading only the $300 would promise too
little to somebody who stays five days.

Many plans use the same words, so there are far fewer different texts than rows. The parser reads each different text once.

## A new column from the vendor

1. The load stops with the name of the column. 2. Find out what it means. 3. Add it to `FILES` in `schema.py`. 4. Run the DAG again: it
continues with the same files, because nothing of them was loaded. The skill `check-plan-delivery` finds this **before** the load.
