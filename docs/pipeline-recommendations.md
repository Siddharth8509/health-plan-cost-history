# Pipeline 2: from the insurers' files to five plans per household

This document explains how a pile of CSV files becomes a ranked list of five health plans for one family. It recalculates the list of one real household from the running
system, so that you can follow with a pocket calculator.

The complete rules are next to the code. This document refers to them and doesn't repeat them:

- [`src/sources/plan_feed/README.md`](../src/sources/plan_feed/README.md): the vendor's files, and how benefit texts are read
- [`src/pipelines/plan_catalogue/README.md`](../src/pipelines/plan_catalogue/README.md): the plan catalogue and the coverage score
- [`src/pipelines/expected_oop/SPEC.md`](../src/pipelines/expected_oop/SPEC.md): the expected yearly cost
- [`src/pipelines/recommendations/SPEC.md`](../src/pipelines/recommendations/SPEC.md): the ranking

The reasons behind the choices are in [`decisions.md`](decisions.md), numbers 13 to 17. All numbers come from the running system on 27 December 2026 (UTC), right after the first load. People, insurers and plans are
invented.

## The problem

The employer gives an allowance, and the employee buys a health plan on the open market. A household in our data can choose from 43 to 109 plans, depending on where it lives. Each has a price, a deductible, a yearly
maximum and forty benefits, described in text such as `In-Network: first 3 visit(s) $50 then 40% after deductible`. Nobody compares that by hand.

The cheapest plan isn't always cheap. For somebody who sees a doctor every week, a plan with a higher price can cost less over the year. So we calculate what each plan would really cost **this**
household, and show the five best, with the reason.

## The path

```mermaid
flowchart TD
    vendor[/The vendor's CSV files<br/>nine per state and plan year/] -->|every night at 02:30| files{Check 1<br/>Are all files of the<br/>day complete?}
    files -->|no| refused[Refused. What people see<br/>stays the last good one]
    files -->|yes| bronze[(bronze.cdc_*<br/>every delivery)]
    bronze --> plans[(silver.dim_plans)]
    bronze --> benefits[(silver.plan_benefit_design)]
    bronze --> prices[(silver.plan_pricing_detailed)]
    plans --> guard{Check 2<br/>Are plans or prices<br/>missing?}
    benefits --> guard
    prices --> guard
    guard -->|yes| refused
    guard -->|no| cost[(gold.expected_oop<br/>expected yearly cost)]
    usage[/assumptions.csv<br/>how often people need care/] --> cost
    cost --> cat[(Plan catalogue in gold<br/>plans, coverage score, prices)]
    score[/score.csv<br/>what makes a plan generous/] --> cat
    cat --> rank[Ranking]
    hr[(gold from pipeline 1<br/>households, allowance, answers)] --> rank
    weights[/weights.csv/] --> rank
    rank --> rec[(gold.plan_recommendations<br/>five rows per enrollment)]
    rec -->|one transaction| app[(serving.plan_recommendations<br/>in the application's database)]
```

Two DAGs do the work. `dag_plan_feed` looks for new files every night and goes as far as the catalogue. The catalogue comes last on purpose: no plan is on sale before we know what it costs.

`dag_recommendations` starts by itself when the catalogue **or** the HR data changed, because both can change a list. It also runs once a day at 06:15 UTC, just after midnight where the employers are. Time passes without
any change in the data: a window that closed yesterday has to freeze its lists.

## The vendor's files

A delivery is a folder: `plan_feed/<delivered>/<year>/<state>/<file>.csv`. There are nine files per state and plan year. Together they answer:

| File | Question |
|---|---|
| `plans` | Which plans exist, and what do they pay for? 110 columns, all read as text |
| `pricings` | What does a plan cost, per price region and age? One column per age, 0 to 65 |
| `zip_counties` | In which price region does an address lie? |
| `service_areas`, `service_area_zip_counties`, `plan_counties` | Where is a plan sold? |
| `counties`, `rating_areas`, `issuers` | The names and lists behind those codes |

### Corrected and repeated deliveries

The vendor always sends complete files and never says what changed. We have three deliveries, for four states:

| Delivered | For | What was in it |
|---|---|---|
| 15 October 2025 | 2026 | 600 plans |
| 1 June 2026 | 2026 again | 596 plans. 18 have another deductible, 4 are gone, the rest is the same |
| 15 October 2026 | 2027 | 600 plans |

```bash
docker compose exec -T trino trino --output-format ALIGNED --execute "
  SELECT _valid_from, _valid_to, _is_active, year, count(*) AS plans
  FROM lakehouse.bronze.cdc_plans GROUP BY 1, 2, 3, 4 ORDER BY 1" 2>/dev/null
```

What happened in June shows the rules:

- **The same file again is skipped.** Of the 36 files, 28 were byte for byte the same as in October. Their checksum said so, and nothing was loaded.
- **A new file closes the one before it**, for the same state and year only. The old rows stay in bronze, with an end date. So we can always say what the vendor told us on a given day.
- **A plan that is gone isn't deleted.** The 4 withdrawn plans have `available_to = 2026-06-01` and keep their last prices, because people are insured with them. They are no longer
  recommended to anybody who chooses after that day.
- **A price without a plan is refused** and counted. There are 12 of those for 2026 and 11 for 2027. The 12 appear twice, because the delivery of June had them as well:

```bash
docker compose exec -T platform-db psql -U platform_admin -d ops -c "
  SELECT recorded_at::date, table_name, reason, row_count, example FROM ops.rejected_rows WHERE pipeline = 'plan_feed'"
```

## The plan catalogue

| Table in gold | One row per | Rows |
|---|---|---|
| `medical_plans` | plan and year | 1,200 |
| `plan_benefits_standardized` | plan and year, with the coverage score | 1,200 |
| `plan_pricing_zip` | plan, year, ZIP code, county and age | 6,581,454 |

**Why the county is in the key.** An American ZIP code belongs to the post office, not to the county. ZIP 43017 lies in two counties, and those lie in two price regions. For a person of 28, plan
`00101OH0080889` costs $697.21 a month on the Delaware County side and $594.71 on the Franklin County side. Of the 547 ZIP codes for 2027, 45 lie in more than one county.

## Two checks before anybody sees a delivery

A new file replaces everything the vendor said before about that state and year. That makes one mistake dangerous: a file that was cut off looks exactly like plans that were withdrawn. So every delivery is checked twice.

| | Check 1: the files | Check 2: the cleaned plans |
|---|---|---|
| When | Before anything is loaded, over all states of that day together | Between silver and gold |
| Refuses, for example | A missing file, a new column, a price or date that can't be read (such as `N/A` or `1,234.50`), a plan on sale without a price, a date in the future, a delivery older than the last one | A plan on sale without a price |
| Refuses, but a person can accept it | More than 30% fewer plans, price lines or addresses than last time | More than 30% fewer plans on sale than the last time it passed |

The complete list is in the [README of the plan feed](../src/sources/plan_feed/README.md#when-a-delivery-is-refused). One bad state refuses the whole day.

**A refused delivery harms nobody.** The plans, prices, costs and lists stay the last good ones, and changes in the HR data are still ranked with them. `dag_plan_feed` fails every night, with an alert, until somebody has solved it.

**A real loss needs the name of a person.** Insurers do leave a state sometimes. Then somebody who knows that says so with `--accept-loss-by`. The name, the moment and what was missing are kept, and the yes counts once, for this delivery.

## One household, recalculated

**Alexis W.** is 30, lives alone in ZIP 76071, Tarrant County, Texas, and had to choose a plan for 2027. (It is the same Alexis as in [`pipeline-history.md`](pipeline-history.md).)

| What we know | Value | From |
|---|---|---|
| Age on the first day of coverage | 30 | `insured`, `onboarding_period` |
| Care Alexis expects | MODERATE, the second of four levels | `insured.anticipated_care_level` |
| "How do you feel about financial risk?" | HIGH: I'll take the chance | `shopping_preference` |
| Allowance of the employer | $550 a month | `onboarding_period.allowance` |
| Decided on | 9 December 2026 | the day the choice was submitted |

**Which day is the first day of coverage?** The one that HR planned, once somebody has decided or the window has closed. Until then it can be later: coverage starts on the first of a month after the choice. So a start that has passed counts as the first of the next month, but never later than 1 December of the plan year.

This is the list:

```bash
docker compose exec -T trino trino --output-format ALIGNED --execute "
  SELECT rank, plan_id, monthly_premium, monthly_premium_after_allowance, expected_medical_cost, expected_yearly_cost, bad_year_cost,
         coverage_score, total_score, label, plans_compared
  FROM lakehouse.gold.plan_recommendations WHERE onboarding_period_id LIKE '282f7c2b-%' ORDER BY rank" 2>/dev/null
```

### Step 1: which plans?

A plan takes part if it has a price for this ZIP code and county, for everybody in the household, and was on sale on 9 December. That goes for 77 plans. One of them is a catastrophic plan: very cheap, and it pays almost nothing
before $12,000. The law allows those only for people under 30. Alexis turned 30 in May, so it is out. **76 plans** remain.

### Step 2: what is the price?

Take the first plan of the list, `00127TX0020001`:

1. `zip_counties` says: ZIP 76071 in county 48439 lies in price region TX03.
2. `service_area_zip_counties` says: this insurer sells its plans there.
3. `pricings` has a line for this plan and region TX03. The column `age_30` says **520.91**.

The allowance is $550.00, more than the price. The rest isn't paid out. So Alexis pays **$0.00** a month, and not a negative amount. For pick 4 it isn't enough: 671.12 − 550.00 = **$121.12** a month.

For a family, the prices of all members are added up. Of the children under 21 only the three oldest are charged. Parents are always charged, also when they are under 21. Who smokes and is 21 or older pays the insurer's tobacco price.

### Step 3: what will care cost?

`assumptions.csv` says how often a person needs each service in a year, and what it costs without insurance. For the level MODERATE in 2027:

| Service | Times a year | Price | Full price |
|---|---|---|---|
| Doctor | 2.5 | $170 | $425.00 |
| Generic drugs | 5 | $23 | $115.00 |
| Lab test | 2 | $58 | $116.00 |
| Specialist | 1.2 | $275 | $330.00 |
| Brand drugs | 0.6 | $315 | $189.00 |
| Diagnostic test | 0.4 | $138 | $55.20 |
| Emergency room | 0.15 | $2,020 | $303.00 |
| Imaging: hospital, physician, centre | 0.12, 0.12, 0.08 | $950, $190, $585 | $183.60 |
| Outpatient physician | 0.06 | $1,490 | $89.40 |
| Outpatient surgery centre | 0.04 | $3,400 | $136.00 |
| Outpatient hospital | 0.03 | $4,560 | $136.80 |
| Ambulance | 0.015 | $1,380 | $20.70 |
| Hospital stay: physician, hospital | 0.03 each | $2,550, $17,500 | $601.50 |
| **Total without insurance** | | | **$2,701.20** |

"0.15 emergency visits" means: three people in twenty go once a year. It is an average, not a prediction about Alexis.

Now what does each plan do with that? Some services have a price of their own from day one. All other bills Alexis pays in full, until the deductible is used up. After that the plan pays its part:

| Pick | Price of its own from day one | Alexis pays for those | And for the other bills | Expected care |
|---|---|---|---|---|
| 1 | first 3 doctor's visits $50 | 2.5 × 50 = 125.00 | 2,276.20. The deductible is $9,000 | $2,401.20 |
| 2 | doctor $50, specialist $100, lab test $50, generic drugs $25 | 125.00 + 120.00 + 100.00 + 115.00 = 460.00 | 1,715.20. The deductible is $8,500 | $2,175.20 |
| 3 | first 3 doctor's visits $50 | 125.00 | 2,276.20. The deductible is $9,000 | $2,401.20 |
| 4 | doctor $20, generic drugs $10, lab test $20, specialist $45, brand drugs $40, diagnostic test $25 | 50 + 50 + 40 + 54 + 24 + 10 = 228.00 | The bills are 1,471.00. The deductible is $750, and after it Alexis pays 20%: 750.00 + 20% of 721.00 = 894.20 | $1,122.20 |
| 5 | the same as pick 4, without the diagnostic test | 218.00 | 1,526.20. The deductible is $1,750 | $1,744.20 |

Pick 2 shows a small rule. Its price for generic drugs is $25, but they cost $23. Nobody pays more than the price, so Alexis pays 5 × $23 = $115.

For somebody who reaches the deductible, it can matter which bill comes first. Nobody knows that, so the calculation goes through the year twice, forwards and backwards, and takes the average. For Alexis both give the same result: in pick 4
every bill after the deductible has the same share of 20%.

**And in a bad year?** With the highest care level the same services would cost $22,020.60 at full price. In four of the five plans Alexis would then reach the yearly maximum, and pay not a dollar more. In pick 4 the bill stops
before that, at $4,820.02. Its maximum is $6,750.

We don't calculate this per person. `gold.expected_oop` has the answer for every plan and 209 kinds of household. Alexis is the kind "one person, moderate care".

A family has limits together, but in most plans each member also has the limits of a single person. Then one ill person doesn't have to use up the deductible of the whole family first. For those plans a family never pays more than its members would pay
if each of them had the plan alone.

### Step 4: four measures

| Pick | Plan | Price | After allowance | Year of premiums | + care = **expected year** | Care in a bad year | Premiums + that = **bad year** | **Coverage score** |
|---|---|---|---|---|---|---|---|---|
| 1 | Bronze 9000 HMO | 520.91 | **0.00** | 0.00 | 0.00 + 2,401.20 = **2,401.20** | 10,350.00 | **10,350.00** | −1.273 |
| 2 | Bronze 8500 First Dollar EPO | 506.25 | **0.00** | 0.00 | 0.00 + 2,175.20 = **2,175.20** | 11,650.00 | **11,650.00** | −0.849 |
| 3 | Bronze 9000 EPO | 499.00 | **0.00** | 0.00 | 0.00 + 2,401.20 = **2,401.20** | 11,100.00 | **11,100.00** | −1.002 |
| 4 | Gold 750 EPO | 671.12 | **121.12** | 1,453.44 | 1,453.44 + 1,122.20 = **2,575.64** | 4,820.02 | **6,273.46** | 1.686 |
| 5 | Gold 1750 First Dollar HMO | 626.31 | **76.31** | 915.72 | 915.72 + 1,744.20 = **2,659.92** | 6,650.00 | **7,565.72** | 1.109 |

The coverage score says how generous a plan is, compared with the average plan of the state: 0 is average, higher is better. This is how pick 1 gets its score. Each "distance" is the number of standard deviations from the average
of the 150 plans in Texas. For the deductible that is (9,000 − 5,250.00) ÷ 3,420.60 = 1.096:

| | Network | Deductible | Yearly maximum | Doctor | Specialist | Generic drugs | Brand drugs | Other brand drugs |
|---|---|---|---|---|---|---|---|---|
| Distance | 1.242 | 1.096 | 0.606 | −0.476 | 1.147 | 1.123 | 1.067 | 0 |
| × weight | 2.5 | 4 | 3 | 1 | 0.5 | 0.6 | 0.2 | 0.2 |

Added up: 10.29. A high number means a lean plan, so the sign is turned around. Divided by the spread of all 150 sums (8.09), that gives −1.273.

### Step 5: points and the total

Dollars and scores can't be added up. So each measure becomes points between 0 and 1, by **place**: how many of the other 75 plans are better?

> points = 1 − (number of better plans ÷ 75)

The total is a weighted average. For the answer HIGH the weights are 0.35 for the premium, 0.45 for the expected year, 0.10 for the bad year and 0.10 for coverage. The parts below are rounded, the total isn't made from the rounded ones.

| Pick | Cheaper plans | Lower expected year | Safer in a bad year | More generous | 0.35 × premium + 0.45 × year + 0.10 × bad year + 0.10 × coverage | **Total** |
|---|---|---|---|---|---|---|
| 1 | 0 → 1 | 2 → 0.9733 | 25 → 0.6667 | 67 → 0.1067 | 0.3500 + 0.4380 + 0.0667 + 0.0107 | **0.8653** |
| 2 | 0 → 1 | 0 → 1 | 42 → 0.4400 | 61 → 0.1867 | 0.3500 + 0.4500 + 0.0440 + 0.0187 | **0.8627** |
| 3 | 0 → 1 | 2 → 0.9733 | 36 → 0.5200 | 62 → 0.1733 | 0.3500 + 0.4380 + 0.0520 + 0.0173 | **0.8573** |
| 4 | 22 → 0.7067 | 6 → 0.9200 | 1 → 0.9867 | 4 → 0.9467 | 0.2473 + 0.4140 + 0.0987 + 0.0947 | **0.8547** |
| 5 | 18 → 0.7600 | 7 → 0.9067 | 9 → 0.8800 | 10 → 0.8667 | 0.2660 + 0.4080 + 0.0880 + 0.0867 | **0.8487** |

The sixth plan has 0.8440 and isn't shown.

Why isn't pick 2 on top? It wins on the two most important measures. But 42 plans are safer in a bad year, against 25 for pick 1. That is just enough to change places: 0.8653 against 0.8627. Picks 4 and 5 are a different kind of
plan: a higher price, and far less to pay when something happens.

To count the better plans yourself:

```bash
docker compose exec -T trino trino --output-format ALIGNED --execute "
  WITH offers AS (
    SELECT z.plan_id,
           greatest(z.base_premium - 550, 0) AS premium,
           greatest(z.base_premium - 550, 0) * 12 + e.medical_expenses AS expected_year,
           greatest(z.base_premium - 550, 0) * 12 + e.medical_expenses + e.risk AS bad_year,
           c.coverage_score
    FROM lakehouse.gold.plan_pricing_zip z
    JOIN lakehouse.gold.medical_plans p ON p.plan_id = z.plan_id AND p.plan_year = z.plan_year AND p.is_available AND p.metal_level <> 'Catastrophic'
    JOIN lakehouse.gold.expected_oop e ON e.plan_id = z.plan_id AND e.plan_year = z.plan_year
     AND e.household_size = 1 AND e.care_level_2_count = 1
    JOIN lakehouse.gold.plan_benefits_standardized c ON c.plan_id = z.plan_id AND c.plan_year = z.plan_year
    WHERE z.plan_year = 2027 AND z.state_code = 'TX' AND z.zip_code = '76071' AND z.fips_code = '48439' AND z.age = 30)
  SELECT plan_id, premium, expected_year, bad_year, coverage_score,
         rank() OVER (ORDER BY premium) - 1 AS cheaper,
         rank() OVER (ORDER BY expected_year) - 1 AS lower_year,
         rank() OVER (ORDER BY bad_year) - 1 AS safer,
         rank() OVER (ORDER BY coverage_score DESC) - 1 AS more_generous
  FROM offers ORDER BY expected_year" 2>/dev/null
```

### Step 6: the label

The label says in a few words why a plan is on the list:

| Pick | Label | Because |
|---|---|---|
| 2 | **Balanced fit** | The best of all 76 on two measures: premium and expected year |
| 1, 3 | **Lowest premium** | The best on exactly one measure. Nine of the 76 plans cost nothing after the allowance, and all nine share the first place |
| 4, 5 | **Strong all-rounder** | Best on none, but at least 0.5 points on all four. The lowest are 0.7067 and 0.7600 |

There is one more label, **Among the five best**, for a plan that is best on none and weak on at least one measure. It sounds modest, and that is the point. The other labels name only what is good. Pick 1 has the highest total, but 67 of the
other 75 plans are more generous. Whoever reads only the label should not think that it is good at everything.

### What if Alexis had answered differently?

The answer about risk changes the weights, and so the order:

| Answer | First | Second | Third |
|---|---|---|---|
| HIGH | Bronze 9000 HMO (0.8653) | Bronze 8500 First Dollar EPO (0.8627) | Bronze 9000 EPO (0.8573) |
| MEDIUM | Gold 750 EPO (0.8947) | Gold 1750 First Dollar HMO (0.8660) | Gold 1000 First Dollar HMO (0.8587) |
| LOW | Gold 750 EPO (0.9273) | Gold 1750 First Dollar HMO (0.8747) | Gold 1000 First Dollar HMO (0.8693) |

With MEDIUM the first four are gold plans, and one bronze plan is left in fifth place. With LOW there is none.

### And what did Alexis choose?

None of the five: a Bronze 9750 HMO, for $496.06 a month before the allowance. In our ranking it is number six, with 0.8440. The enrollment report shows it as `chose_a_recommended_plan = false`, and `rank_of_chosen_plan` is empty.

For 2026 Alexis did take our first pick. That was a catastrophic plan, still allowed at 29.

## A decided list never changes

On 9 December at 18:44 in Chicago, Alexis submitted the choice. In UTC it was the 10th by then. From that moment the list is **frozen** (`is_frozen`, `decided_at`). If the vendor corrects a price next spring, Alexis's list stays as it was. Otherwise it would look as if people had
ignored our advice, although they never saw it. The same happens when somebody waives, and at midnight after the last day of the window. That means midnight in Chicago, where the employers are. Midnight in UTC would be six in the evening there.

If HR gives somebody more time after all, the list becomes an open one again.

| Plan year | Lists | Frozen | Still open |
|---|---|---|---|
| 2026 | 9,092 | 9,092 | 0 |
| 2027 | 7,758 | 7,408 | 350 |

Only the 350 open lists are calculated again in every run. Usually nothing changes, and then nothing is written.

The first load replays the past with `--as-of`: it calculates the lists as of 31 May, 1 June (with the vendor's correction) and 14 October 2026 with the plans known on those days, and then those of today. A list that is already frozen is never replaced
by such an older view. The whole order is in `src/dags/helpers/order.py` (`FIRST_LOAD`). The integration tests start their own small platform with the same list.

## Back to the application

`job_publish_recommendations.py` makes the table `serving.plan_recommendations` in the application's own database equal to our lists: 84,250 rows. The application needs no connection to the lakehouse, and keeps working when the lakehouse is down.

- **Only the rows that differ are written.** The job compares all lists with what is online. Then it deletes, changes and adds what is different. No list changed? Then it writes 0 rows.
- **One transaction for all years.** Readers see the old lists or the new ones, never half of them, and they can read on meanwhile. A second publication waits until the first is finished, because it compares with what that one writes.
- **It refuses to publish** when there is nothing to publish, or when a year with ten people or more is missing or would shrink by more than 30%. An empty table in the application is worse than one from yesterday. A person can accept a smaller or missing year with their name, but never an empty table.
- **Its login may only write in the schema `serving`**, and the change capture of pipeline 1 ignores that schema. So the two pipelines can't feed each other in a circle.
- **Our table is the same as last time? Then it doesn't even compare.** The job remembers the version of the table that it published last.

```bash
docker compose exec -T source-db psql -U hr_admin -d hr_app -c "
  SELECT rank, plan_id, expected_yearly_cost, total_score, label, is_frozen
  FROM serving.plan_recommendations WHERE onboarding_period_id::text LIKE '282f7c2b-%' ORDER BY rank"
```

## How to run it

```powershell
.\run.cmd run dag_plan_feed         # look for new files now. The rest follows by itself if there are any
.\run.cmd run dag_recommendations   # rank again and publish
```

| You want to | Do |
|---|---|
| Load a new delivery | First the skill `check-plan-delivery`. It uses the same rules as check 1, but **before** the files are stored |
| Start a new plan year | The skill `load-plan-year`. `assumptions.csv` needs lines for that year, otherwise the cost job stops and says so |
| Change how often people need care, or the prices | Edit `assumptions.csv`, build, and run `dag_plan_feed`. The job keeps a checksum of the file, and calculates every plan again. The open lists follow |
| Change what makes a plan generous | Edit `src/pipelines/plan_catalogue/score.csv`, build, and run `dag_plan_feed`. Every plan gets a new coverage score, and the open lists follow |
| Change the weights | Edit `weights.csv`, build, and run `dag_recommendations`. Each line must add up to 1. The open lists follow, frozen ones stay |
| Run it again | Just start it. Each step remembers how far it got, and writes only what is new |

"Build" means `docker compose --profile jobs build spark-job`: the jobs read the copy of the CSV file inside the image.

## When it stops

| Message | Meaning |
|---|---|
| `The delivery of ... is refused, and nothing of it was loaded` | Check 1. The message names every reason, and the command that shows them again: `tools.check_delivery --stored <day>` |
| `new columns [...]. Find out what they mean, then add them to schema.py` | One of those reasons. After that, build the image. The next run continues with the same files |
| `Unexpected file ...` or `Unknown vendor file ...` | A file lies in the wrong place, or is one we don't know. It stops the load, because skipping it would hide a mistake. The message ends with the command that moves it away |
| `Too few plans` | Check 2. A state lost more than 30% of its plans, or a plan on sale has no price |
| `holds a delivery that didn't pass the check` | Somebody started a gold job by hand while check 2 fails. Solve check 2 first |
| `assumptions.csv has no usage and prices for ...` | A new plan year. See the skill `load-plan-year` |
| `... enrollments with a list are gone` | More than 30% of the enrollments of a plan year have disappeared from gold. That is usually a mistake in the data. Look at pipeline 1. If it is right, a person can accept it |
| `Not published` | A plan year is missing, or much smaller than online. The application keeps the old lists. Find out why gold is smaller. If it is right, a person can accept it |
| `Waits for ...: expected_oop is already from a newer delivery` | No error. The job for plans and prices failed after the costs were written, so the ranking is skipped until it succeeds |

The command to accept lost lists is at the end of the message itself. It needs the plan year and a name, and counts once: for that year, for ranking and publishing. The steps are in the [runbook](runbook.md#an-update-failed).

For a refused delivery there are four ways out. Ask the vendor before you choose:

1. **The vendor sends new files.** Store them under a new date, and move the bad ones out of the way: `tools.check_delivery --set-aside <day>`.
2. **It is right that there is less.** `tools.check_delivery --stored <day> --accept-loss-by "<name>"`. It accepts only a loss, never a missing file or a wrong column.
3. **Our code can't read something new.** Repair the code and build the image. The same delivery is read again on the next run.
4. **An earlier delivery was loaded under a wrong date**, so the right one is refused as older. Take that one back: `spark-job src/sources/plan_feed/job_take_back.py <day>`. It deletes rows in bronze, so the owner decides.
   All steps are in the [runbook](runbook.md#a-vendor-delivery-is-bad), case 5.

The commands of 1 and 2 start with `docker compose --profile jobs run --rm --no-deps tools-job`, that of 4 with `docker compose --profile jobs run --rm --no-deps`.

## What this is not

It is a sorted list with reasons, not a promise and not medical or financial advice. **How often people need care, and what it costs, is invented** for this project, in a realistic order of size. So the order of the plans is
plausible, but the dollar amounts of expected care are not. Whoever uses this for real decisions has to replace `assumptions.csv` with claims data.
