# The reports: dbt on Trino

This document explains the two reports, and the figures behind the dashboards: what each answers, what one row is, which rules are in there, and what happens when a test fails.

The worked examples use real records. Their numbers come from the running system on 27 December 2026 (UTC), right after the first load. The people are invented. What every column means is in
[`data-dictionary.md`](data-dictionary.md). See the [model checks](../tools/check_dbt_rules.py) for naming and layout rules.

## Why dbt, next to Spark?

Spark moves data and builds history. That is programming. The rules in a report change often, and the people who know them read SQL. dbt keeps every rule as a small SQL file with a description and tests, and runs them in
the right order. The SQL itself is executed by Trino.

One agreement keeps this healthy: **a calculation exists once**. Premiums and rankings are made in gold, because the application needs them too. dbt only reads them.

## What there is

| Table in `lakehouse.reports` | Question | One row is | Rows | For |
|---|---|---|---|---|
| `mrt_main_enrollment_report` | Who chose what, what does it cost, where does it stand, did they follow our advice, and did the insurer change the plan afterwards? | one enrollment | 17,299 | Account managers, operations |
| `mrt_affordability_report` | Is the employer's allowance high enough by law? | one employee in one month | 90,434 | Employers and their compliance advisers |
| `mrt_business_figures` | The totals of both, for the dashboards | one question, year, day, company and answer | 20,291 | Grafana |

The first two have rows about people. A dashboard should never see that. So the third report holds only totals, without names. After every good build it is copied to the table `ops.business_figure` in Postgres, and Grafana reads it
there, in milliseconds.

There are three schemas, because a report must be tested **before** somebody reads it:

| Schema | Holds | Who reads it |
|---|---|---|
| `reports_build` | Everything dbt makes, good or bad | Only dbt, and you when you look for a mistake |
| `reports` | Copies of the reports that passed all tests | People |
| `reports_history` | The snapshot. The only thing dbt can't build again | dbt |

A fourth one, `reports_dev`, exists only while somebody [tries a change](#how-to-add-a-column).

## Lineage

```mermaid
flowchart LR
    subgraph gold and silver
        hr[(Enrollments, chosen plans,<br/>households, now<br/>gold)]
        hist[(Companies, employees,<br/>allowances, every version<br/>silver)]
        plans[(Plans and prices<br/>gold)]
        rec[(Recommendations<br/>gold)]
    end
    subgraph seeds
        demo[/demo_employers/]
        naics[/naics_code_to_industry/]
        pct[/affordability_threshold_by_year/]
    end
    subgraph intermediate
        emp[int_employers]
        er[int_enrollment_records]
        hh[int_enrollment_household]
        em[int_employee_months]
        att[int_employee_<br/>attributes_by_month]
        silver[int_lowest_cost_<br/>silver_plan]
        allow[int_employee_<br/>month_allowance]
    end
    snap[(snapshot<br/>snp_medical_plans)]
    main[[mrt_main_enrollment_report]]
    aff[[mrt_affordability_report]]
    fig[[mrt_business_figures]]

    hr --> er & hh
    demo --> emp
    naics --> emp
    hist --> emp & em & att & allow & main & aff
    emp --> em & main & aff
    em --> att & silver & allow & aff
    att --> silver & allow & aff
    plans --> silver & snap & main & fig
    pct --> aff & fig
    er --> main & hh
    hh --> main
    snap --> main
    rec --> main
    silver --> aff
    allow --> aff
    main --> fig
    aff --> fig
    main & aff & fig --> ok{All tests<br/>passed?}
    ok -->|yes| pub[(schema reports)] --> people[People]
    ok -->|yes, only the totals| pg[(ops.business_figure)] --> graf[Grafana]
```

The diagram leaves out two things. Between the sources and the rest there is one more layer: 17 `stg_` views. Each reads one source table and gives clearer names and real dates. And there is `int_forgotten_plan_versions`, which no report uses. It
[watches the snapshot](#rule-3-did-the-plan-change-after-somebody-chose-it).

| Layer | What belongs there | Stored as |
|---|---|---|
| `staging/stg_*` | One source table, renamed and typed | view |
| `intermediate/int_*` | One rule, that is needed twice or is easier to test alone | view |
| `marts/mrt_*` | What people read | table |

dbt reads gold for "now". It reads silver for "back then", and for everything that may have been deleted since: gold forgets a deleted record, silver doesn't. **No report reads bronze.** Only the watch on the snapshot does, because nothing else knows what the
vendor sent. It also reads the run log, to know which deliveries passed their check.

### Seeds: small lists that somebody maintains

| Seed | Holds | Why not in the code |
|---|---|---|
| `affordability_threshold_by_year` | The share of income that coverage may cost: 9.96% for 2026, 10.22% for 2027 | The tax authority publishes a new one every year. It is a fact with a source |
| `demo_employers` | Three test companies | Two have a flag in the application. The third one was forgotten there, as happens in real systems |
| `naics_code_to_industry` | The official names of industries | A public list from the Census Bureau |

A plan year without a percentage doesn't pass silently. From 1 October the test `assert_next_years_percentage_is_known` warns that next year's line is missing. Without it the months of that year say `No percentage yet`, and all others stay right.

## Rule 1: where does an enrollment stand?

The application has several fields that together say how far somebody is. The operations team uses twelve phrases, and there is one more for what we don't know. The macro `enrollment_status` (`dbt/macros/business_rules.sql`) translates one into the other. **The first line that applies wins**:

| | Phrase | When |
|---|---|---|
| 1 | Election Active: Has Not Started | The window is open, and the employee never logged in |
| 2 | Election Active: Started | The window is open |
| 3 | Waived Election | Said no, and the coverage period hasn't started |
| 4 | Coverage Waived | Said no |
| 5 | Cancelled | The last day of the coverage lies before the first one: somebody left the company, or chose again |
| 6 | Deadline Passed | Nothing submitted, and the window has closed |
| 7 | Pending Election Window | Nothing submitted, and the closing day is still to come |
| 8 | Unknown | The application has a state that nobody has told us about |
| 9 | Cancelled | The plan is over, and the insurer never confirmed it |
| 10 | Election Submitted | Chosen, but not sent to the insurer |
| 11 | Enrollment in Progress | Sent, or waiting for the first payment |
| 12 | Coverage Ended | The insurance is over |
| 13 | Coverage Active | The insurance is running |
| 14 | Enrollment Confirmed | The insurer said yes, and the insurance hasn't started |

```bash
docker compose exec -T trino trino --output-format ALIGNED --execute "
  SELECT enrollment_status, count(*) FROM lakehouse.reports.mrt_main_enrollment_report GROUP BY 1 ORDER BY 2 DESC" 2>/dev/null
```

The order matters. Somebody who says no may still have a plan in the cart. Without lines 3 and 4 in front, that person would show up as "Deadline Passed".

**"Cancelled" and "Coverage Ended" are not the same.** The application says `ENDED` for both. But a cancelled plan never insured anybody, so it may not count as coverage. Only the last three phrases do.

**The dates count too, not only the states.** The application changes its states at night. If that didn't happen, a window that closed yesterday would still look open, and a plan that ended on 31 December would still look active in January. So a window past its last day is closed for us,
whatever the application says, and a plan past its last day has ended.

**A day is a day where the employers are** (`business_time_zone`, Chicago). The ranking of plans and the dashboards use the same time zone for "today". Most people choose a plan in the evening. In UTC it is the next day by then, and somebody who was in time would seem to be late.

One trap: the field `is_active` of an enrollment means "the window to choose is open". It does **not** mean "the insurance is active".

The status depends on today's date. So the same enrollment can have another status tomorrow, without any change in the data. The unit test `ut_enrollment_status` pretends that it is 1 December 2026 and checks every phrase.

## Rule 2: is the allowance high enough by law?

> The price of the **cheapest silver plan** at the employee's address and age, for the employee alone, minus the **allowance**, may not be more than a **percentage of income**.

The answer matters to two parties:

- **To every employee.** Only somebody whose allowance is *not* affordable may refuse it and get tax credits instead.
- **To a large employer** (in short: 50 or more full-time employees on average in the year before; 120 part-time hours a month count as one). It can get a fine for a full-time employee whose allowance is too low, or who gets none at all. The column `can_be_fined` marks exactly those rows. For part-time staff and small employers, a low allowance costs no fine.

Both are decided per month. That is why the report has one row per employee **and month**.

### A worked example: Alexis W.

Alexis is the employee from [`pipeline-history.md`](pipeline-history.md): paid by the hour, got a raise on 17 March, and went from part-time to full-time on 14 April. The employer is a large one, in Texas.

```bash
docker compose exec -T trino trino --output-format ALIGNED --execute "
  SELECT month, employment_type, state, silver_plan_premium, monthly_allowance, employee_pays, monthly_income, percent_of_income,
         most_the_employee_may_pay, affordability, allowance_missing, can_be_fined
  FROM lakehouse.reports.mrt_affordability_report WHERE employee_id LIKE '8d4c9d5e-%' ORDER BY month" 2>/dev/null
```

| Month | Works | Cheapest silver plan | Allowance | Alexis pays | Income that counts | Percentage | May pay at most | Affordable? |
|---|---|---|---|---|---|---|---|---|
| January 2026 | part-time | 625.16 | 250 | 375.16 | 983.33 | 9.96% | 97.94 | No, $277.22 is missing |
| April 2026 | part-time | 625.16 | 250 | 375.16 | 983.33 | 9.96% | 97.94 | No, $277.22 is missing |
| May 2026 | full-time | 625.16 | 555 | 70.16 | 1,406.25 | 9.96% | 140.06 | Yes |
| January 2027 | full-time | 704.23 | 550 | **154.23** | 1,406.25 | 10.22% | **143.72** | **No, $10.51 is missing** |

The answer turns twice. The months in between look like the month before them. January 2027, step by step:

1. The yearly pay is 22,500. By the hour that is 22,500 ÷ 2,080, and times 130 hours it is 1,406.25 a month.
2. 1,406.25 × 10.22% = **143.72**. That is the most Alexis may have to pay.
3. The cheapest silver plan costs 704.23. The employer gives 550.00. Alexis pays **154.23**.
4. 154.23 is more than 143.72. The employer would have to add **10.51** a month.
5. Alexis works full-time now and the employer is a large one. So this month can cost a fine (`can_be_fined`). In the months of part-time work, with far more missing, it couldn't.

With a salary of the same 22,500 the answer would have been yes: a twelfth is 1,875.00, and that gives a limit of 191.63.

### Which income counts?

We don't know what the rest of the household earns. The law knows that employers don't, and allows them to use the **rate of pay**. The macro `monthly_income` follows that method:

- **Full-time and paid by the hour:** 130 hours times the hourly pay, although a normal month has 173. The offer must be affordable in a short month as well. The application stores the pay of a year of 2,080 hours, so from May on Alexis has 22,500 ÷ 2,080 × 130 = 1,406.25.
- **Everybody else:** a twelfth of the yearly pay. That includes part-time staff paid by the hour: we don't know their hours, and they can't cause a fine.
- **A raise during the year doesn't count.** The pay at the start of the plan year does. That is why April looks like January, although the raise came in March: 11,800 ÷ 12 = 983.33. A pay cut does count, right away. More hours are no raise either: for somebody who goes from
  part-time to full-time, by the hour or with a salary, the comparison starts in the first full-time month of that year. By the hour that follows from the law, which compares hourly rates. For a new salary the law describes no such case, so that is our reading.
- **No pay on record, or a pay of 0,** means that we can't tell. We don't guess: a guess could cost a company a fine.

### Everything as it was on the 1st

Alexis went full-time on **14 April**. April still counts as part-time, with the allowance for that class, and the new one counts from May.

It is the same with an address. Theresa B. (id `b7efbb85-...`) moved from Arizona to Ohio on 6 March. In March the cheapest silver plan costs 526.57, the price in Arizona. From April on it costs 489.07, the price in Ohio.

The report asks silver: which version was true on the 1st of the month, at midnight where the employers are? This is what the history of pipeline 1 is for. Address, class, pay and allowance are all looked up like that, and also whether the company was a large employer at that moment. A report about March gives the
same answer in December as it gave in March.

More details:

- **The last month is always next month.** It is a forecast (`is_forecast`), and uses what we know today.
- **Somebody was entered a few days late?** Then there is no version for the 1st. The first known version is used, and `was_entered_late` says so.
- **Somebody left and came back?** The employee's record only knows the current period. The earlier ones are in `eligibility_history`, and count as well.
- **Only silver plans on the public exchange count**, and only in months in which the insurer really sold them.
- **Age** is the age in the first month of the plan year. Everybody older than 64 pays the price of 64.
- **An allowance was replaced?** The amount that was valid on the 1st counts. One that was entered later only counts when there was none before.
- **Who is eligible in which month** comes from the last thing we know about somebody, and not from what was known in that month. If HR corrects such a date, rows for past months appear or disappear.

### What was deleted keeps its past

HR sometimes deletes an employee, a company or an enrollment round. Gold forgets it at once. The report doesn't: the months before the deletion did happen, and somebody may have acted on them. So those months stay, and only the ones after it are gone.

There is one exception, for **typing mistakes**. Who deletes a record within a month (31 days) after it was entered made a mistake, for example the same employee entered twice. Such a record never counted, in no month. "Entered" is the application's own `created_at`, and not
the start of our history, which may be years later. Without the exception every slip of the finger would stay in the report for ever. The rule is in `dbt/macros/history.sql`.

The enrollment report is different: it shows the enrollments that exist now. An enrollment that HR deletes disappears from it.

### When there is no yes or no

| Answer | Means |
|---|---|
| `No allowance for this class` | The employer pays nothing for people of this class and age. Many do that for part-time staff. For full-time staff of a large employer it can cost a fine |
| `No silver plan at this address` | There is nothing to compare with |
| `Incomplete record` | The pay, the kind of work, the class, the address or the date of birth is missing. The test `assert_records_are_complete` names the employees |
| `No percentage yet` | Nobody has added the percentage of that year yet |

They are honest answers only when something really is missing. When a join breaks, everybody would get one of them. So the test `assert_nobody_stays_without_an_answer` looks whether the last two are right.

The border is tested by the unit test `ut_affordability`: an income of $3,000 gives a limit of $298.80. Paying exactly $298.80 is affordable, and one cent more isn't. The limit is rounded to the nearest cent, as in the regulation's own example (26 CFR 54.4980H-5(e)(2)(v), example 6).

## Rule 3: did the plan change after somebody chose it?

The vendor replaces files and doesn't say what changed. Our catalogue then shows the new deductible, and nobody remembers the old one. But people signed up for the old one. They need a call.

So dbt keeps a **snapshot**. After every delivery it compares the catalogue with what it knew. When the vendor's own change date (`vendor_updated_at`) is newer, it closes the old version and adds a new one. It is the same idea as silver in pipeline 1.

S. (enrollment `4a978f49-...`) chose a silver plan on 4 November 2025. The snapshot has two versions of that plan for 2026:

| Version | From | Until | Deductible |
|---|---|---|---|
| 1 | 2025-10-15 | 2026-06-01 | 3,250 |
| 2 | 2026-06-01 | | 3,750 |

```bash
docker compose exec -T trino trino --output-format ALIGNED --execute "
  SELECT submitted_at, plan_name, deductible_when_chosen, deductible_now, was_plan_corrected
  FROM lakehouse.reports.mrt_main_enrollment_report WHERE onboarding_period_id LIKE '4a978f49-%'" 2>/dev/null
```

The report takes the version that was true at the moment of the choice, and the version of today: `deductible_when_chosen` 3,250, `deductible_now` 3,750, `was_plan_corrected` true. People who chose the same plan after 1 June saw 3,750 from the beginning. They aren't marked. (The plan is called "Silver 3750", also in the first delivery. That file had the wrong amount.)

`was_plan_withdrawn` says that the insurer doesn't sell the plan any more. The dashboard shows both kinds as people who need a call, but only while their plan isn't over and wasn't cancelled.

Good to know:

- Only the deductible and the yearly maximum for one person are compared. A changed copay isn't noticed.
- **The snapshot trusts the vendor's change date.** If the vendor corrects a value and forgets to change `vendor_updated_at`, the old value is overwritten and nobody is marked for a call. Only the test `assert_we_know_what_people_saw` below can still notice it.
- When we repair our own reading of a vendor's text, the vendor's date stays the same. So before every snapshot, the open version takes over the repaired values and keeps its dates: it is no new version, because with the same date we take it that the insurer changed nothing. Versions that are already closed stay as
  they are.
- **Never drop the snapshot table, and never just rename it.** dbt can build everything else again from its sources, but not this one. It only knows what it has seen. With another name or schema dbt starts an empty one, and `was_plan_corrected`
  is false for everybody. Move the old table first.
- **A lost history doesn't go unnoticed.** Three tests watch the snapshot:

| Test | Compares the snapshot with | When it finds something |
|---|---|---|
| `assert_corrections_are_remembered` | The vendor's deliveries, version by version | Warns up to ten, then stops the reports. One can happen, when two deliveries arrive between two builds. More means that the history is gone |
| `assert_the_snapshot_follows_our_repairs` | Our catalogue: the newest version has to say the same | Stops the reports |
| `assert_we_know_what_people_saw` | The deductible and the maximum that the application itself wrote down when somebody chose | Warns up to a hundred, then stops the reports |

The first one looks only for versions that **people could see** (`int_forgotten_plan_versions`). A delivery that was refused, and then replaced by a better one, never reached the catalogue. Nobody chose a plan from it, so there is nothing to remember.

## The figures for the dashboards

`mrt_business_figures` has 18 questions (`topic`), for example `enrollment` (how the yearly choice went), `advice` (did they follow us?), `allowance` (is it enough by law?) and `allowance_fine` (whose low allowance can cost the employer a fine?). The full list is in `dbt/models/marts/_marts.yml`.

```bash
docker compose exec -T trino trino --output-format ALIGNED --execute "
  SELECT item, sum(value) FROM lakehouse.reports.mrt_business_figures WHERE topic = 'advice' GROUP BY 1, sort_order ORDER BY sort_order" 2>/dev/null
```

**An employee counts once per plan year.** The enrollment report has one row per *enrollment*, and that isn't the same. Somebody who marries in May is asked again, and has two rows for the year. Counting rows would count that person twice, or as "Missed the deadline" while
the plan from before simply goes on. So the best answer of the year wins: chose a plan, then still deciding, then said no, then missed the deadline, then the invitation was cancelled. Of two chosen plans, a cancelled one gives way.

The exceptions: `covered_by_month` and the allowance topics count somebody once per month, and the item `People` of `covered_today` counts the family as well. `plans_compared`, `plans_on_sale` and `allowance_limit` don't count people at all.

**Covered means that the insurer said yes.** Somebody who still waits for the insurer isn't covered yet, although the plan may have started by the calendar.

The test `assert_business_figures_add_up` compares the totals with the two reports. A dashboard that forgets somebody, or counts them twice, is worse than none.

## The tests

On 27 December, one build had 114 data tests and 13 unit tests. All passed, without a warning. They fall into nine groups:

| Group | Example | Finds |
|---|---|---|
| What makes a row unique | `onboarding_period_id` in the enrollment report | A join that doubles people |
| Nobody gets lost | `assert_every_enrollment_is_in_the_report`, `same_number_of_rows_as` | A join that loses people |
| Counted a second way | `assert_every_eligible_month_is_in_the_report` | A rule that is wrong, but gives a complete table |
| Known values | Every status is one from a list | Data that nobody has thought about |
| Numbers agree with each other | `assert_business_figures_add_up`, "affordable" = nothing is missing | A wrong calculation |
| What only we can remember | The three tests on the snapshot, and `assert_snapshot_versions_do_not_overlap` | A snapshot that lost its history |
| What people typed, and two systems that should agree | `assert_dates_can_be_read`, `assert_nobody_has_two_plans`, `assert_our_premium_equals_the_application` | A mistake in the application. It names the records |
| Reminders | `assert_next_years_percentage_is_known`, `assert_no_company_left_the_reports`, `assert_the_report_looks_ahead` | Something that a person has to do or confirm |
| Rules, on invented rows | The unit tests in the two files `_unit_tests.yml` | A rule that is wrong at its border |

### One typing mistake may not stop everybody

A test on **our own calculation** fails at the first wrong row. A test on **what people type**, or on two systems that should agree, is different: one wrong date in one company is no reason to hold back the reports of all the others. Such a test warns and names
the rows. Only above a hundred (`too_many_wrong_rows` in `dbt_project.yml`) it fails too, because a hundred are no typing mistakes any more.

That is allowed only where the model can live with the wrong row. It counts it once, or says that it doesn't know.

### What happens when a test fails?

**The reports that people read stay as they were.** So do the dashboards.

dbt itself can't promise that. It replaces a table first, and tests it afterwards. So it works in `reports_build`, and `src/utils/dbt_runner.py` copies the reports to `reports` only when the command was `build` and all of it ended without an error.

A real case, from 26 December at 19:06. We had just added the test `assert_nobody_has_two_plans`. It found 218 pairs of plans of one person that overlap, because the application hadn't ended the old plan after a life event. (By now that test only warns up to a hundred. 218 would still stop the reports.) Then:

1. The enrollment report in `reports_build` had already been replaced. In `reports` it was still the one from 18:47.
2. dbt skipped `mrt_business_figures` and its tests, because they depend on that report.
3. The command failed. Nothing was copied, not even the allowance report, although all its tests had passed.

| The failed test is on | What dbt skips |
|---|---|
| The history of an HR table: the last check of the eight rules (`scd2_valid`) found a mistake | Everything. The DAG stops before dbt starts, because dbt can't see such a mistake |
| A source, because it is too old (`freshness`): nobody has looked for new HR data for more than 6 hours. For plans and recommendations that is only a warning | The whole build. It doesn't start |
| A rule, in a unit test | The model with that rule, and everything after it |
| A model, a seed or the snapshot | Everything after it |
| A test that only warns: the reminders, and the tests with a limit as long as they stay below it | Nothing. It is written down, and the reports are published |

In every case but the last, the DAG fails, and Grafana sends an alert. There is no automatic second try: the same test gives the same answer. Look here first:

```bash
docker compose exec -T platform-db psql -U platform_admin -d ops -c "
  SELECT run_at, resource_type, name, status, failures, message FROM ops.dbt_result
  WHERE status IN ('fail', 'error', 'runtime error', 'warn') ORDER BY id DESC LIMIT 20"
```

Then find the cause. The rows with the mistake are still in `reports_build`. Never make a test weaker so that it passes.

## How to run it

The DAG `dag_dbt_reports` starts by itself after every run of the recommendations, and once a day at 06:45 UTC, soon after midnight in Chicago. The reports say who is covered **today**, so they have to move on also when the recommendations failed and called nobody.
It asks whether the last check of the history was good, checks how fresh the sources are, and then builds and tests everything in about a minute and a half.

```powershell
.\run.cmd run dag_dbt_reports     # now, through Airflow
.\run.cmd test dbt                # with the files as they are on disk. Publishes too, if every test passes
```

There are two ways to start dbt by hand, and the difference matters:

| Service | Uses | Writes to | Publishes |
|---|---|---|---|
| `dbt-dev` | The files on your disk | `reports_dev` | Never. It sets off no alert and doesn't touch the snapshot |
| `dbt-job` | The files inside the image. It is what the DAG starts | `reports_build` | After a `build` in which every test passed |

```bash
# try one report, and build everything it needs
docker compose --profile dev run --rm --no-deps dbt-dev build --select "+mrt_affordability_report"
# what uses this model?
docker compose --profile dev run --rm --no-deps dbt-dev ls --select "int_employers+" --resource-type model
```

Two rules for `dbt-job`:

- **Use `build`, not `run`.** `run` makes the models without testing them. So nothing is published after it.
- **Don't run two builds at the same time.** They write to the same tables.

## How to add a column

Example: the affordability report should also show the network type (HMO, PPO ...) of the cheapest silver plan.

1. **Does it exist already?** Yes: `network_type` is in `stg_medical_plans`. If it were missing there, you would add it to the staging model first.
2. **Carry it through the lineage.**
   - `int_lowest_cost_silver_plan.sql`: add `network_type` to the CTE `silver_plans`, `s.network_type` to `ranked`, and `network_type` to the last select.
   - `mrt_affordability_report.sql`: add `s.network_type as silver_plan_network_type` to `calculated`, and `c.silver_plan_network_type` to the last select.
3. **Describe and test it** in `_marts.yml`: a description, and `accepted_values` because the values come from a fixed list. A column with a new *rule* also needs a unit test, with a case on each side of the border.
4. **Personal data?** Names and email addresses go through `mask_name` or `mask_email`. A birth date, an address or a personal number doesn't belong in a report.
5. **Check and build, aside.** The `@` builds the model, everything after it, and what those need:

   ```bash
   docker compose --profile dev run --rm dev python3 -m tools.check_dbt_rules
   docker compose --profile dev run --rm --no-deps dbt-dev build --select "@int_lowest_cost_silver_plan"
   ```

6. **Compare** `reports` with `reports_dev`. The number of rows, and how many are "Affordable" and "Not affordable", must not move. If they do, a join has doubled or lost somebody:

   ```bash
   docker compose exec -T trino trino --output-format ALIGNED --execute "
     SELECT 'before' AS version, affordability, count(*) FROM lakehouse.reports.mrt_affordability_report GROUP BY 2
     UNION ALL
     SELECT 'after', affordability, count(*) FROM lakehouse.reports_dev.mrt_affordability_report GROUP BY 2 ORDER BY 2, 1" 2>/dev/null
   ```

7. **Publish.** Now the image gets your files, so the scheduled runs use them too. Afterwards, remove what you tried out:

   ```powershell
   docker compose --profile jobs build dbt-job
   .\run.cmd run dag_dbt_reports
   docker compose exec -T trino trino --execute "DROP SCHEMA lakehouse.reports_dev CASCADE"
   ```

8. **Update the dictionary.** `tools.data_dictionary --refresh` reads the columns from Trino and writes [`data-dictionary.md`](data-dictionary.md) again. The whole command is at the top of `tools/data_dictionary/__main__.py`. It takes the description from `_marts.yml`, and complains when there is none.
