# Runbook

What to do when something is wrong. The first thirteen sections have the same names as the alerts, so you can search for the subject of the email.

| Alerts | Other situations |
|---|---|
| [An update failed](#an-update-failed) | [A DAG hangs](#a-dag-hangs) |
| [Data is getting old](#data-is-getting-old) | [A vendor delivery is bad](#a-vendor-delivery-is-bad) |
| [HR changes are not coming in](#hr-changes-are-not-coming-in) | [Which code made this number?](#which-code-made-this-number) |
| [The HR database is filling up](#the-hr-database-is-filling-up) | [Rebuild a silver or gold table](#rebuild-a-silver-or-gold-table) |
| [There is a mistake in the history](#there-is-a-mistake-in-the-history) | [Resync after capture lost its place](#resync-after-capture-lost-its-place) |
| [Our numbers are not right](#our-numbers-are-not-right) | [The disk is full](#the-disk-is-full) |
| [A report check failed](#a-report-check-failed) | [The laptop slept](#the-laptop-slept) |
| [Updates have stopped](#updates-have-stopped) | [Forgotten password](#forgotten-password), and [change a password](#change-a-password) |
| [A service does not answer](#a-service-does-not-answer) | [Make a backup, and put it back](#make-a-backup-and-put-it-back) |
| [Far more records than usual were refused](#far-more-records-than-usual-were-refused) | [Upgrade a part that holds data](#upgrade-a-part-that-holds-data) |
| [The storage is nearly full](#the-storage-is-nearly-full) | [Start completely clean](#start-completely-clean) |
| [A column in the HR database changed](#a-column-in-the-hr-database-changed) | |
| [We can't check everything](#we-cant-check-everything) | |

**Three rules**

1. Find the cause before you repair anything. Running the same thing again is always allowed: every job continues where it stopped, and a second run changes nothing.
2. Ask the owner before you delete or overwrite data. Those steps are marked **Ask first**.
3. Never loosen a check to make it pass. Accepting a loss that the vendor confirmed is something else: it has a command, and it stays on record.

All commands are for PowerShell, in the project folder. All times in the data are UTC. Steps marked *(untested)* follow from the code or from the manual of the
tool, but nobody has tried them here yet. The others are either only questions, or commands that the project uses itself.

## The first five minutes

```powershell
.\run.cmd status
```

It shows which services run, and the latest result of every step. Then the two questions that solve most cases:

```powershell
# What failed, and why?
docker compose exec -T platform-db psql -U platform_admin -d ops -c "SELECT id, pipeline, layer, table_name, finished_at::timestamp(0) AS failed_at, left(message, 200) AS message FROM ops.job_run WHERE status = 'failed' ORDER BY id DESC LIMIT 10"

# What is running or waiting now?
docker compose exec -T platform-db psql -U platform_admin -d airflow -c "SELECT dag_id, run_id, task_id, state, try_number, start_date::timestamp(0) FROM task_instance WHERE state IN ('running', 'queued', 'scheduled', 'up_for_retry') ORDER BY start_date"
```

The complete log of a step is in Airflow: http://localhost:8080, choose the DAG, the run, the red step, *Logs*. Read the **first** error. The last lines are usually only
Java closing down.

Airflow shows names in words. This is how they belong together:

| In Airflow and on the dashboards | DAG |
|---|---|
| HR data | `dag_hr_history` |
| Health plans and prices | `dag_plan_feed` |
| Plan recommendations | `dag_recommendations` |
| Reports | `dag_dbt_reports` |
| Accuracy check | `dag_data_quality` |
| Weekly clean-up | `dag_iceberg_maintenance` |
| First load | `dag_load_history` |

---

# The alerts

## An update failed

**How you notice.** Email, and "Updates that failed" on the page Updates. The last run of a pipeline ended in an error, after two more tries. A check that fails and a job that refuses the data aren't tried again, so then the email comes at once.

**What it means for the people who use the data.** They see the data from before. Nothing is lost, and nothing is half written. How bad it is depends on the pipeline: HR data
gets old within hours, plans can wait a day.

**First look.** The list "What went wrong" on the page Updates, or the first question above. Then find the message here:

| The message says | Cause | Do |
|---|---|---|
| `... table(s) failed: ...` | One or more tables stopped the job | The real reason is in the same list, at the name of that table |
| `Stopped without a report` | The container was killed: out of memory, Docker stopped, or the laptop was switched off. Or the scheduler was killed, and the next job removed the one it had left behind | Did the same step succeed afterwards? Then do nothing. Otherwise run it again. If it happens twice, see whether something else uses much memory: `docker stats --no-stream` |
| `CommitFailedException` | Two jobs changed the same table at the same time. One was started by hand | Run it again, alone |
| `... versions break the history rules`, `The check scd2_valid failed for ...` | | [There is a mistake in the history](#there-is-a-mistake-in-the-history) |
| `... records differ` | | [Our numbers are not right](#our-numbers-are-not-right) |
| `The delivery of ... is refused`, `was loaded before, and now has other content`, `Unexpected file`, `Unknown vendor file` | The vendor's files aren't complete, or not as we know them. Nothing of them was loaded | [A vendor delivery is bad](#a-vendor-delivery-is-bad) |
| `Too few plans: ...`, `holds a delivery that didn't pass the check` | The check between silver and gold said no | [plan_counts](#plan_counts) |
| `... is not a file that we know, so nothing was loaded` | Something that capture didn't write lies in `hr/app/`. HR data stands still for all tables, because skipping a file in silence could lose changes | Find out who put it there. Then move it out of `hr/app/`, at http://localhost:9001, bucket `landing` *(untested)* |
| `... comes as ..., but the table has ...` | A column got a type in which something would get lost | [A column in the HR database changed](#a-column-in-the-hr-database-changed) |
| `assumptions.csv has no usage and prices for ...` | A new plan year. Its assumptions are missing | Skill `load-plan-year`, step 2 |
| `... enrollments with a list are gone` | More than 30% of the enrollments of a plan year disappeared at once. It is a mistake in the data much more often than a decision, so the lists stay as they are | Is `gold.onboarding_period` complete? See [source_vs_gold](#source_vs_gold). If it is right that they are gone, **ask the owner**. With a yes: `docker compose --profile jobs run --rm --no-deps tools-job src.pipelines.recommendations.losses --plan-year 2028 --accept-loss-by "<name of the owner>"`, with the year from the message. Then `.\run.cmd run dag_recommendations`. The yes counts once, for that year and a loss of that size, for ranking and publishing. If more is gone by then, the job stops again |
| `Not published: ...` | A plan year is missing, or more than 30% smaller than what the application has now. The application keeps the lists it has | Find out why `gold.plan_recommendations` is smaller. If it is right, **ask the owner**, and use the same command as in the line above. Nobody can accept `there is nothing to publish`: then the whole table is empty |
| `Waits for ...: expected_oop is already from a newer delivery` | No error: the ranking was skipped. The plans and prices are older than the costs, because their job failed after the costs were written. The lists stay as they are | Find the error of "Health plans and prices" in this table, and solve it. The ranking follows by itself |
| `dbt build failed: ...` | | [A report check failed](#a-report-check-failed) |
| `dbt freshness failed: ...` | The HR data is more than 6 hours old. Old plans or recommendations only give a warning, after 26 hours | [Data is getting old](#data-is-getting-old), then `.\run.cmd run dag_dbt_reports` |
| `The history is already loaded` | Somebody started the first load again | Nothing. It is refused on purpose, and nothing was changed |
| `The files and the HR database are already in place` | An earlier first load stopped before its end | Run `.\run.cmd load-history` again. It skips what is there, and goes on where it stopped |
| `Setting ... is missing` | A container started without its settings | `.\run.cmd up` |

**Fix.** Solve the cause, then run the pipeline again:

```powershell
.\run.cmd run dag_hr_history
```

**How you know it is fixed.** The command ends with `finished: success`. The alert ends with the next good run, within a few minutes.

## Data is getting old

**How you notice.** Email with the name of the update. "Is everything up to date?" on the page Overview says "Late". The last good update of the HR data is more than 2 hours old, or one of the
others (plans, recommendations, reports, accuracy check) more than 26 hours, and that has been so for 15 minutes.

**What it means for the people who use the data.** Everything is correct, but as of an earlier moment. A new employee may still be missing in the reports.

**First look.** Is the schedule switched off, and when is the next run?

```powershell
docker compose exec -T platform-db psql -U platform_admin -d airflow -c "SELECT dag_id, is_paused, next_dagrun_create_after::timestamp(0) AS next_run_utc FROM dag ORDER BY dag_id"
```

**Fix.**

| You see | Do |
|---|---|
| `is_paused` is `t` | Somebody switched it off. Ask why, then use the switch next to the DAG in Airflow |
| `next_run_utc` lies in the past | The scheduler isn't working: [Updates have stopped](#updates-have-stopped) |
| The laptop slept or was off | Wait 10 minutes: [The laptop slept](#the-laptop-slept) |
| Runs start, and fail | [An update failed](#an-update-failed) |
| A run has been busy or waiting for long | [A DAG hangs](#a-dag-hangs) |

To update at once, start the DAG that is late, for example `.\run.cmd run dag_hr_history`. Late recommendations or reports: `.\run.cmd run dag_recommendations`. The reports follow by themselves.

**How you know it is fixed.** "Is everything up to date?" is green, and the alert ends.

## HR changes are not coming in

**How you notice.** Email, about 8 minutes after the last sign of life. "Last sign of life" on the page Updates is red after 5 minutes, and the page Overview says "Cut off". The capture service, which copies
changes from the HR database, normally gives a sign every 15 seconds, also when nothing changes. The service can be running and still be silent: without a starting point it says nothing on purpose, so that
this alert comes.

**What it means for the people who use the data.** Changes made in the HR application from now on are missing, until capture is back. Nothing is lost: Postgres keeps them, up to 5 GB. Only if capture's bookmark in Postgres is gone, or the
HR database was moved or put back, changes are being lost right now. Then don't wait with the resync.

**First look.**

```powershell
.\run.cmd logs capture
docker compose exec -T platform-db psql -U platform_admin -d ops -c "SELECT heartbeat_at::timestamp(0), last_event_at::timestamp(0), pg_size_pretty(backlog_bytes) AS waiting, now()::timestamp(0) AS now FROM ops.capture_status"
```

(Ctrl+C leaves the log.)

**Fix.**

| The log says | Do |
|---|---|
| Nothing new, or the service isn't in the list of `.\run.cmd status` | `docker compose up -d capture` |
| It can't reach the database or the file storage | Repair that service first. Capture tries again by itself |
| `Postgres deleted changes we had not read yet` | [Resync after capture lost its place](#resync-after-capture-lost-its-place) |
| `There is no starting point, so changes are being missed` | Capture's bookmark in Postgres is gone, also after a move to a new server, or a resync stopped halfway. [Resync](#resync-after-capture-lost-its-place) |
| `This is another HR database (...) than the one we followed until now` | It was moved or restored, or a standby (a second server that waits to take over) took over. Capture read nothing. [Resync](#resync-after-capture-lost-its-place) |
| `The HR database was put back to an earlier moment` | The same server, with an older copy of its data. Capture read nothing. [Resync](#resync-after-capture-lost-its-place) |
| `Waiting for a starting point` | The first load hasn't been done yet: `.\run.cmd load-history` |
| `... doesn't log its old rows` | A new table in the HR database. [Resync](#resync-after-capture-lost-its-place): it switches that on, and copies the table |

**How you know it is fixed.** `heartbeat_at` is less than a minute old and `waiting` goes down to about 0. Then `.\run.cmd run dag_hr_history` brings the changes to gold.

## The HR database is filling up

**How you notice.** Email. "Changes the HR system keeps for us" on the page System rises above 500 MB, for more than 5 minutes.

**What it means for the people who use the data.** The same as in the section above: new changes are missing. And it can hurt others: the HR application writes to that disk. Our setting stops at 5 GB. Postgres then
throws the changes away to protect the application, and we need a resync. On a server without that limit, the disk would fill up and the application would stop.

**First look.** How much room is left, and is capture connected?

```powershell
docker compose exec -T source-db psql -U hr_admin -d hr_app -c "SELECT slot_name, active, wal_status, pg_size_pretty(safe_wal_size) AS room_left FROM pg_replication_slots"
```

| `active` | `wal_status` | Meaning |
|---|---|---|
| `t` | `reserved` or `extended` | Capture is reading, but behind. Look again in a few minutes: does `room_left` grow? |
| `f` | `reserved`, `extended` or `unreserved` | Nobody reads. Start capture **now**, before `room_left` is 0 |
| any | `lost` | Too late. [Resync](#resync-after-capture-lost-its-place) |

**Fix.** Start capture: `docker compose up -d capture`. If it runs and `room_left` doesn't grow, look for a transaction that somebody forgot to close. Postgres can't forget anything while it is open:

```powershell
docker compose exec -T source-db psql -U hr_admin -d hr_app -c "SELECT pid, usename, state, xact_start::timestamp(0) AS open_since, left(query, 60) AS query FROM pg_stat_activity WHERE xact_start < now() - interval '10 minutes'"
```

Ask the person who opened it to close it.

**How you know it is fixed.** `active` is `t`, and `room_left` is back near 5 GB (a little over 5,100 MB on a quiet day).

## There is a mistake in the history

**How you notice.** Email with the name of the table. "Mistakes in the history" on the page Accuracy isn't 0. The run of "HR data" stopped at the step "Check that the history has no gaps".

**What it means for the people who use the data.** For some records there are two true versions at one moment, or none. Gold wasn't touched, so the application and the recommendations keep the last good data. No table in gold gets
new data until this is solved. The reports also read the history itself, so they aren't built again until the check is good. They keep the content of the last good build.

**First look.** Which rule is broken?

```powershell
docker compose exec -T platform-db psql -U platform_admin -d ops -c "SELECT table_name, failed_count, checked_at::timestamp(0), details FROM ops.data_check WHERE check_name = 'scd2_valid' AND NOT passed ORDER BY id DESC LIMIT 5"
```

| Rule in `details` | Meaning |
|---|---|
| `two_active_versions`, `overlap`, `same_change_twice` | Two versions claim the same moment. Often: somebody wrote to the table by hand |
| `gap_without_a_delete`, `last_but_neither_active_nor_deleted` | A moment without a version. Often: a row was removed by hand |
| `ends_before_it_starts`, `active_but_not_the_last`, `active_but_has_an_end` | A version was changed by hand, or there is a mistake in the code |

**Fix.** Build the table again from bronze: [Rebuild a silver or gold table](#rebuild-a-silver-or-gold-table). If the same mistake comes back after a rebuild, it is in the code
(`src/sources/hr/job_silver_hr_scd2.py`). Write a test that shows it first.

**How you know it is fixed.** `.\run.cmd run dag_hr_history` ends with success. It checks a rebuilt table again before it touches gold. Then bring the reports up to date: `.\run.cmd run dag_dbt_reports`.

Every hour the check looks at the tables with news. Once a day, in the DAG "Accuracy check", it looks at all of them.

## Our numbers are not right

**How you notice.** Email. It names the promise that is no longer true and, in the description, the name of the check. This is the most serious alert: everything may have run without an error, and the result
is still wrong. Follow the part for that check.

### source_vs_gold

"Our copy equals the HR system": every morning, each record in gold is compared with the HR database, column by column (all except `updated_at`).

**What it means for the people who use the data.** Some records are wrong in gold, and in everything built on it. The number of records says how bad it is. Say so to the people who used the reports today.

**First look.** Which records, and which columns?

```powershell
docker compose exec -T platform-db psql -U platform_admin -d ops -c "SELECT table_name, failed_count, skipped_count, checked_at::timestamp(0), details FROM ops.data_check WHERE check_name = 'source_vs_gold' AND NOT passed ORDER BY id DESC LIMIT 5"
```

`details` shows up to five examples per table, and what was compared: `columns_compared`, `left_out`, and `not_in_gold` for columns that the HR database has and gold doesn't. `skipped_count` are records with a
change that is still on its way. They aren't wrong.

| The example says | Usually |
|---|---|
| names of columns | A change was missed, or somebody changed gold by hand |
| `(missing in gold)` | A new record never arrived |
| `(only in gold)` | A delete never arrived. Were all records of the table removed at once? Then somebody used `TRUNCATE`, which capture can't see. Resync |
| one column, for all records of the table | The column is new. See [A column in the HR database changed](#a-column-in-the-hr-database-changed) |
| the same record every day, with a moment | A value that no file can hold, such as `infinity` as a moment (`timestamp`). It is empty in gold, and listed under "What we refused, and why". Correct it in the HR application |
| the same record every day, with a number | `NaN` or `Infinity`. It is empty in gold, and usually not listed, because Postgres leaves it out of its change log. Correct it in the HR application |

**Fix.** Follow one record through the layers, and find the first one that is wrong. The skill `reconcile-mismatch` has all the questions. In short:

| First wrong layer | Fix |
|---|---|
| Bronze doesn't have the change | Is capture running? Then `.\run.cmd run dag_hr_history`. If the change is really lost: [resync](#resync-after-capture-lost-its-place) |
| Bronze is right, silver isn't | [Rebuild](#rebuild-a-silver-or-gold-table) silver, then gold |
| Silver is right, gold isn't | [Rebuild](#rebuild-a-silver-or-gold-table) gold |
| Everything is right, and the check says no | A mistake in the comparison. Write a test that shows it |

After a `TRUNCATE`, a resync also repairs a table that is still empty: its old records get a delete.

**How you know it is fixed.** `.\run.cmd run dag_data_quality` ends with success. It takes about 3 minutes.

### history_vs_app_log

"Our history equals the HR system's own log": the application writes a line of its own when an address, a class or a kind of job changes. For each line, our version of that moment must be the same.

**What it means for the people who use the data.** Today's data can still be right, but the past isn't: which class or address somebody had in some month. The allowance report depends on that.

**First look.** The check stores only the number of differences. This shows them:

```powershell
docker compose exec -T trino trino --output-format ALIGNED --execute "WITH entry AS (SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY employee_id, _valid_from ORDER BY _change_seq DESC) AS n FROM lakehouse.silver.employee_change_log WHERE event_timestamp >= TIMESTAMP '2026-01-01 00:00:00 UTC') WHERE n = 1), pair AS (SELECT l.employee_id, l._valid_from AS logged_at, v._valid_from AS our_version_from, l.class AS log_class, v.class AS our_class, l.zip_code AS log_zip, v.zip_code AS our_zip, v.id IS NULL OR ROW(l.residential_address, l.zip_code, l.fips_code, l.county_resolution_source, l.state, l.rating_area, l.class, l.custom_class_category, l.employment_type, l.wage_type) IS DISTINCT FROM ROW(v.address, v.zip_code, v.fips_code, v.county_resolution_source, v.state, v.rating_area, v.class, v.custom_class_category, v.employment_type, v.wage_type) AS wrong, row_number() OVER (PARTITION BY l.employee_id, l._valid_from ORDER BY CASE WHEN substr(l._change_seq, 1, 20) = substr(v._change_seq, 1, 20) THEN 0 ELSE 1 END, v._change_seq DESC) AS n FROM entry l LEFT JOIN lakehouse.silver.employee v ON v.id = l.employee_id AND (substr(l._change_seq, 1, 20) = substr(v._change_seq, 1, 20) OR (l._valid_from >= v._valid_from AND l._valid_from < v._valid_to))) SELECT employee_id, logged_at, our_version_from, log_class, our_class, log_zip, our_zip FROM pair WHERE n = 1 AND wrong LIMIT 20"
```

It looks for our version the way the check does: first the one that was saved in the same transaction, then the one that was true at that time. No version of ours at all (`our_version_from` is empty) means a gap. A version with
other values means that a change is missing or stands in the wrong place.

**Fix.** [Rebuild](#rebuild-a-silver-or-gold-table) `employee` and `employee_change_log`, one after the other. If the differences stay, look at the times: they started during a period in which capture was away? Then a
resync repaired the present, but not the past, and that can't be repaired. Write down which period it is.

**How you know it is fixed.** The question above gives no rows, and `.\run.cmd run dag_data_quality` ends with success.

### plan_counts

"No health plans went missing": after cleaning a delivery, a state and year has more than 30% fewer plans on sale than when the check last passed, or some plans have no price.

**What it means for the people who use the data.** Nothing changes for them. The check stands before gold: plans, prices, expected costs and lists stay the last good ones, and changes in the HR data are still ranked with them. But they get
older, and `dag_plan_feed` fails every night until this is solved. The reports go on with the last good plans, and only warn that the plan data is old. So nothing forces you to solve it, except the email every night. Until then `silver` holds plans that gold doesn't have, so don't answer questions from there.

**First look.**

```powershell
docker compose exec -T platform-db psql -U platform_admin -d ops -c "SELECT checked_at::timestamp(0), passed, details -> 'lost' AS lost, details -> 'unpriced' AS without_price, details -> 'accepted' AS accepted FROM ops.data_check WHERE check_name = 'plan_counts' ORDER BY id DESC LIMIT 5"

# What was refused while cleaning, and what does the delivery itself look like?
docker compose exec -T platform-db psql -U platform_admin -d ops -c "SELECT recorded_at::timestamp(0), table_name, reason, row_count, example FROM ops.rejected_rows ORDER BY id DESC LIMIT 10"
docker compose --profile jobs run --rm --no-deps tools-job tools.check_delivery --stored <date>
```

The delivery was already counted once before it was loaded, with the same limit. So if this second check fails, our own code often couldn't read something, for example a new way to write a deductible.

**Fix.**

| Cause | Do |
|---|---|
| Our code can't read a text | Teach it, **with a test**: `src/sources/plan_feed/benefit_text.py`. Then `docker compose --profile jobs build` and `.\run.cmd run dag_plan_feed`. Silver is built again every night until the check passes, so nothing else is needed |
| The vendor really stopped that many plans, and confirms it | **Ask the owner.** With a yes, write down who says so. It counts once, for this delivery, and stays in the results of the check: `docker compose --profile jobs run --rm --no-deps tools-job tools.check_delivery --stored <date> --accept-loss-by "<name of the owner>"`, then `.\run.cmd run dag_plan_feed` |
| The files are wrong | Ask for corrected, complete files: [A vendor delivery is bad](#a-vendor-delivery-is-bad), case 3 |

A plan without a price can't be accepted by anybody.

**How you know it is fixed.** `.\run.cmd run dag_plan_feed` ends with success, and the newest line above has `passed` = `t`. New lists follow by themselves.

## A report check failed

**How you notice.** Email with the number of checks. The list "Report checks that failed" on the page Accuracy names them.

**What it means for the people who use the data.** Reports and dashboards keep their content from before. It is right, but it gets older. dbt builds and tests in a schema of its own, `reports_build`, and only copies the tables to `reports` when every test has passed.

**First look.**

```powershell
docker compose exec -T platform-db psql -U platform_admin -d ops -c "SELECT run_at::timestamp(0), resource_type, name, status, failures, left(message, 150) AS message FROM ops.dbt_result WHERE status IN ('fail', 'error', 'runtime error') ORDER BY id DESC LIMIT 10"
```

`fail` is a rule that found rows. `error` is a query that couldn't run. The new rows are in `lakehouse.reports_build`, so you can compare them with the good ones in `lakehouse.reports`. A check has the name of a file in `dbt/tests/`, or a name built from the check, the model and the column, as listed in the `.yml` file next to the model.

**Fix.** Is the data wrong, or the rule?

- **The data is wrong:** go back to the layer where it comes from. If gold differs from the HR system, see [source_vs_gold](#source_vs_gold).
- **The data is right, and new:** for example a status that didn't exist before. Decide what it means, and change the model or the list of allowed values. Try it out in a schema of its own, where nothing is published:
  `docker compose --profile dev run --rm --no-deps dbt-dev build --select "+mrt_affordability_report"`. Then rebuild the image: `docker compose --profile jobs build dbt-job`.
- **Trino didn't answer:** run it again.

Then `.\run.cmd run dag_dbt_reports`.

**How you know it is fixed.** The run ends with success, and the alert ends a few minutes later. It looks at the last run that built something.

## Updates have stopped

**How you notice.** Email, 5 to 6 minutes after the last sign of life. It names the part of Airflow that is silent: `airflow-scheduler`, which starts everything, or `airflow-dag-processor`, which reads what there is to start.

**What it means for the people who use the data.** Nothing is updated any more. Everything that is there stays correct, and capture keeps collecting changes.

**First look.**

```powershell
.\run.cmd status
.\run.cmd logs airflow-scheduler      # or airflow-dag-processor
```

**Fix.** Start what isn't running:

```powershell
docker compose up -d
```

A part that crashed is started again by Docker itself. One that somebody stopped or killed (`docker stop`, `docker kill`) isn't: `docker compose up -d airflow-scheduler`. Was a job busy at that moment? It runs on, the next job removes it, and its
step is done again. That can take about 5 minutes after the restart, and leaves a line `Stopped without a report`.

If the part from the email was running, but does nothing: `docker compose restart airflow-scheduler airflow-dag-processor`.

Is it running, and are DAGs still being started? Then only the signal is missing. It goes through `statsd-exporter`. See whether that one runs, and restart the two parts of Airflow: they look up the address only when they start.

**How you know it is fixed.** `next_run_utc` in [Data is getting old](#data-is-getting-old) lies in the future, and the next run starts at five past the hour. The missed runs are made up for with one run.

## A service does not answer

**How you notice.** Email with the name of the service. "Services" on the page System shows it in red.

**What it means for the people who use the data.**

| Name in the email | Service | What doesn't work |
|---|---|---|
| Query engine | `trino` | SQL questions and the reports. History and recommendations go on |
| File storage | `minio` | Everything that reads or writes data. Capture waits |
| Table list | `catalog` | Every job and every SQL question: nobody can find a table. Capture goes on |
| Schedule website | `airflow-api` | The Airflow screen, and all updates: running tasks talk to it |
| Platform database | `platform-db`, or its helper `postgres-exporter` | If it is the database: Airflow, all jobs and most dashboards. If it is the helper: only measurements |
| HR database | `source-db`, or its helper `source-db-exporter` | If it is the database: capture and the HR application. If it is the helper: only measurements |
| Measurements | `prometheus` | Half of the page System, and the alerts built on it |

Capture and the other two parts of Airflow have alerts of their own. Not watched by any alert: `docker-proxy`, `grafana` and `mail`. When Grafana is down, there is no alert at all. When `docker-proxy` is down, every job fails, and you get "An update failed".

**First look.** `.\run.cmd status`, then the log of that service, for example `.\run.cmd logs trino`.

**Fix.**

```powershell
docker compose up -d              # starts what is missing
docker compose restart trino      # if it runs, but doesn't answer
```

Does it stop again and again? Look at the memory with `docker stats --no-stream`. Trino normally uses 2.6 to 2.9 GB of its 3.25 GB, so that alone means nothing. Is Docker itself short of memory? See the needs in the [README](../README.md).

**How you know it is fixed.** `.\run.cmd status` says `healthy` or `Up`, and http://localhost:9090/targets shows everything as *up*.

## Far more records than usual were refused

**How you notice.** Email with the name of the table. More than 100 of its records were refused in the last 24 hours, and more than five times as many as on a usual day of the last month. A few refused records are normal and send no email.

**What it means for the people who use the data.** What was refused is left out, so something may be missing on the pages: a plan, a price, or a list of recommended plans. Everything else was loaded.

**First look.** The list "What we refused, and why" on the page Accuracy, or the same as a question, with one example for each reason:

```powershell
docker compose exec -T platform-db psql -U platform_admin -d ops -c "SELECT table_name, reason, sum(row_count) AS refused, min(example) AS example FROM ops.rejected_rows WHERE recorded_at > now() - interval '1 day' GROUP BY table_name, reason ORDER BY refused DESC LIMIT 10"
```

**Fix.** Usually an insurer or the vendor changed the form of a file.

| The reason says | Do |
|---|---|
| `price for a plan that is not in the plans file`, `no metal level or yearly limit`, `no key`, `different lines for the same key`, `same line twice in one file` | The files are wrong or not complete. Follow [A vendor delivery is bad](#a-vendor-delivery-is-bad): look at the delivery with `--stored`, and ask for corrected files. It is loaded already, so it is case 3 |
| `text not understood` | A benefit is written in a new way, and our code can't read it. The first line of the table in [plan_counts](#plan_counts) says how to teach it |
| `no plan is sold at this address` | Households without a list. Did the vendor leave out an area? Look at the delivery, as in the first line |
| `... is not written like 2026-10-01 (...)` | A date in the HR application is wrong, so we can't make a new list for this enrollment. It keeps the list it had, if it had one. The example names the enrollment, and the reason ends with the column. Correct `date_of_birth` in `app.insured`, or the other two in `app.onboarding_period`. The list follows by itself |
| `...: a value that doesn't fit ..., left empty` | It comes from the HR application. The record itself is loaded, only this value is empty. The example names the record. Correct the value in the application |

**How you know it is fixed.** The next delivery has as few refused records as usual. That the alert ends proves nothing: it only looks at the last 24 hours, so it ends a day later in any case.

## The storage is nearly full

**How you notice.** Email, about 6 minutes after less than a tenth of the storage is free. "Room for more data" on the page System shows how much is left. It is about Docker's own disk, where all data is.

**What it means for the people who use the data.** Nothing yet. When it is full, no update can finish. What is stored stays correct.

**First look.** `docker system df` shows what takes the room. Other projects in the same Docker count as well.

**Fix.** First make room, then clean the tables. In this order, because the clean-up needs some room itself:

1. `docker builder prune` and `docker image prune`. They remove leftovers of builds, also those of your other projects. The next build takes longer.
2. `.\run.cmd run dag_iceberg_maintenance`. It removes versions of the tables that nobody needs any more. It also runs by itself once a week.
3. Still not enough? The other steps are in [The disk is full](#the-disk-is-full).

**How you know it is fixed.** "Room for more data" shows more than a tenth, and the alert ends a few minutes later. Look at the free room of the Windows disk too: it can be full earlier, and no alert sees that.

## A column in the HR database changed

**How you notice.** Email with the name of the table: the daily check `known_columns` found a column that we don't know, or one that is no longer there. Or the run of "HR data" fails with `... comes as ..., but the table has ...`. Or the accuracy check names one column for many records of a table.

**What it means for the people who use the data.** After a refused type, HR data stands still: the run stops at its first step, so **no** table gets news, not only the one with the new type. People keep the data from before. After a new column nothing stands still, but the column may
be missing or empty in gold. After a new name or a removed column, a report that reads the old name gets less and less, because the old column becomes empty record by record.

**First look.** After a refused type, the message names the table, the column, the old and the new type. For the email, ask which columns are `new` and which are `gone`. `coded` are the new ones in which something looks like a personal number:

```powershell
docker compose exec -T platform-db psql -U platform_admin -d ops -c "SELECT table_name, details -> 'new' AS new, details -> 'coded' AS coded, details -> 'gone' AS gone, checked_at::timestamp(0) FROM (SELECT DISTINCT ON (table_name) * FROM ops.data_check WHERE check_name = 'known_columns' ORDER BY table_name, id DESC) latest WHERE NOT passed"
```

Do records differ, too? `differs` has the columns that aren't equal, for one record:

```powershell
docker compose exec -T platform-db psql -U platform_admin -d ops -c "SELECT table_name, details -> 'not_in_gold' AS not_in_gold, details -> 'examples' -> 0 -> 'differs' AS differs, checked_at::timestamp(0) FROM ops.data_check WHERE check_name = 'source_vs_gold' AND (NOT passed OR details ? 'not_in_gold') ORDER BY id DESC LIMIT 5"
```

**Fix.**

| What changed | Do |
|---|---|
| A new column, empty for the records that exist | It appears in gold by itself, with the first change in that table. Somebody has to look at it: is it personal? The steps are in the [README of the HR data](../src/sources/hr/README.md#a-column-that-nobody-has-looked-at-yet). Until that is done, the check fails every day |
| A new column with a value for every record (`DEFAULT`) | [Resync](#resync-after-capture-lost-its-place). Postgres fills in the value without writing a change, so nobody else hears of it. Until then the accuracy check fails every day. The steps of the line above, too |
| A column got another name | For us it is a new column, and the old one gets no values any more. Postgres writes no change for it. So until a record changes, it has its value under the old name and nothing under the new one, and the accuracy check fails. 1. Look for the old name in `src/` and `dbt/`, and put the new one there. What reads the past needs both: `coalesce(new_name, old_name)`. Change the name in `src/sources/hr/ddl/schema.sql`, too: that is the list of columns we know. 2. `.\run.cmd up`. 3. Right after it, a [resync](#resync-after-capture-lost-its-place): every record gets a new version, with its value under the new name and the old column empty. The versions from before keep theirs under the old name. Until the resync has brought the new column, a report that asks for it stops, and people keep the one from before *(untested)* |
| A column was removed | The tables keep it. A record has its last value in gold until its next change, and is empty after that. The older versions in silver keep theirs. Does nothing read the column? Then take it out of `src/sources/hr/ddl/schema.sql` and run `.\run.cmd up`, so that the check passes again. Otherwise ask first what replaces it, before a report shows half of it. A resync makes it empty for all records at the same moment *(untested)* |
| A new or renamed column with **social security numbers or tax numbers** | Usually they are stored as a code already. In a column that nobody has looked at yet, `src/sources/hr/personal.py` goes by the name of the column, and in text by the form of each value. The rules, and what to do then: [README of the HR data](../src/sources/hr/README.md#a-column-that-nobody-has-looked-at-yet). **There is a gap:** in a column of numbers with a name that says nothing, such as `reference bigint`, and in a text in an unusual form, such as `6661 23456`, they are stored so that anybody can read them. The check only reports the column. Do you know of such a column **before** the application changes? Add its name to `PII_COLUMNS` in `src/sources/hr/tables.py`, and run `.\run.cmd up`. Can the application not wait? Then `docker compose stop capture` first. Postgres keeps the changes until capture is back. Did it happen already? Stop capture and tell the owner: the numbers are in the landing files and in all three layers |
| A column of the key got another name | The pipeline can't follow that: the names are in `PRIMARY_KEYS`, in the same file, and in every table. Plan it with whoever changes the application, before they do it |
| A number that got more room (`integer` to `bigint`, more digits before the decimal point) | Nothing. The tables get wider too |
| Any other type | **Ask first**, because it changes the layout of three tables. Keep the old values under another name in bronze, silver and gold, then resync. The statements are in [`src/sources/hr/README.md`](../src/sources/hr/README.md#a-column-gets-another-type) *(untested on the full data)* |

**How you know it is fixed.** `.\run.cmd run dag_data_quality` ends with success, and the first question above shows no table any more. Look at both: a column that we don't know doesn't stop the run.

## We can't check everything

**How you notice.** Email. For two minutes the platform database or the measurements gave no answer to our alerts.

**What it means for the people who use the data.** Nothing by itself. But the other alerts stay as they were, so nobody hears of new problems, or that an old one is solved.

**First look.** `.\run.cmd status`. Does another email name a service? Then start with that one.

**Fix.**

1. Is `platform-db` or `prometheus` not running? `docker compose up -d`, then read why it stopped: `.\run.cmd logs platform-db`.
2. Do both run? Then Grafana isn't allowed to read a table, or its password is wrong. `.\run.cmd test dashboards` names the question that gets no answer.

**How you know it is fixed.** The alert ends by itself, about a minute after the answers are back.

---

# Other situations

## A DAG hangs

**How you notice.** `.\run.cmd run ...` keeps showing the same line, or a run in Airflow has been busy for much longer than usual.

**What it means for the people who use the data.** Usually nothing: only one heavy job runs at a time, and the others wait. That isn't a hang.

**First look.** The second question in [The first five minutes](#the-first-five-minutes). Compare with what is normal:

| DAG | Normal |
|---|---|
| HR data | 1 to 2 minutes, with or without changes |
| Health plans and prices | 3 to 3.5 minutes for one delivery |
| Plan recommendations | 1 to 1.5 minutes |
| Reports | 1.5 minutes |
| Accuracy check | 3 minutes. 6 when an hourly update comes in between |
| Weekly clean-up | 1 to 1.5 minutes |
| First load | 23 minutes, of which 21 in Airflow |

**Fix.**

| You see | Do |
|---|---|
| One step `running`, others `scheduled` or `queued` | Wait. The slot is busy |
| `waiting for its turn` | Another run of the same DAG is busy. Yours follows |
| Everything is waiting, and nothing is running | Is the DAG switched off in Airflow? A run you start there waits forever. `.\run.cmd run` refuses, and shows the command that switches it on |
| "Update the HR data first" takes long | The accuracy check waits for the DAG "HR data". Look at that one |
| `up_for_retry` | It failed, and tries again after a minute or more. The log says why |
| One step has been `running` for 10 times as long as normal | Look at its log. Does it still write lines? |

A step is stopped after 45 minutes, that of the weekly clean-up after two and a half hours, and a run at its own limit (see [architecture.md](architecture.md#4-what-starts-what)). If you can't wait: open the run in Airflow and mark it as failed. Airflow then stops the container *(untested)*. The
containers of jobs are listed with:

```powershell
docker ps --filter "label=benefits-lakehouse.job"
```

Stopping a job is safe: a table is changed completely, or not at all.

**How you know it is fixed.** The list of waiting steps is empty, or moves. Then run the DAG once more.

## A vendor delivery is bad

**How you notice.** "Health plans and prices" fails, or somebody sees strange prices. Best of all: you check before you load.

**What it means for the people who use the data.** Usually nothing: a delivery that isn't complete is refused as a whole, and people keep the last good plans and prices. Only cases 3 and 5 below reach them.

**First look.** The check only reads, and it uses the same rules as the load:

```powershell
# files that are not loaded yet
docker compose --profile jobs run --rm --no-deps tools-job tools.check_delivery data/incoming/2027-03-01
# files that are already in storage
docker compose --profile jobs run --rm --no-deps tools-job tools.check_delivery --stored 2026-10-15
```

| A line marked | Means |
|---|---|
| `blocks` | Loading this would do damage: a missing file, a line that was cut off, a new column, a price or date that can't be read, a plan that nobody could buy. The load refuses it, and nobody can accept it |
| `loss` | More than 30% fewer plans, price lines or addresses where plans are sold, or 10% fewer addresses with a price region. The load refuses it, until a person says that it is right |
| `look at` | It can be loaded, but a person should have an opinion |

The skill `check-plan-delivery` explains each of them.

**Fix.**

**Case 1: not stored yet.** Don't load it. Ask the vendor. Nobody has noticed anything.

**Case 2: stored, and the load refused it** (`The delivery of ... is refused`). Nothing of that day was loaded, also not the states that were fine. Every night will fail until somebody decides. The reports go on with the last good plans, and warn that they are old.

| It is | Do |
|---|---|
| Incomplete or wrong | Move the files out of the way, to `refused/plan_feed/<date>/` in the same storage. Nothing is deleted: `docker compose --profile jobs run --rm --no-deps tools-job tools.check_delivery --set-aside 2027-03-01`. Then ask the vendor for complete files, and store them under a new date |
| Right: there really is much less (`loss`), and the vendor confirms it | **Ask the owner.** With a yes: `docker compose --profile jobs run --rm --no-deps tools-job tools.check_delivery --stored 2027-03-01 --accept-loss-by "<name of the owner>"`. It counts once, for this delivery |
| A new column that we want | Find out what it means, add it in `src/sources/plan_feed/schema.py`, and rebuild with `docker compose --profile jobs build` |
| A file that was loaded before, and was replaced afterwards (`now has other content`) | `--set-aside` with the date of that file. It moves only the replaced file; what was loaded stays loaded. Store the correction under a new date |
| `dated ..., and today is ...` | The date of the folder lies in the future, so probably the year is wrong. `--set-aside` with that date, then store the files under the right date. Does the line also say `It was loaded, so take it back`? Then case 5 |
| `older than the delivery of ...`, and `That one is dated in the future` | The delivery that was loaded before has a wrong date. Case 5 |
| `was loaded for a part. Run dag_plan_feed again` | The load stopped halfway. Run it again; it goes on with the other files |
| `Unexpected file` or `Unknown vendor file` | A file lies in the wrong place, or is of a kind we don't know. **Ask first** whether we need it. If not, the message ends with the command that moves it to `refused/`, ready to copy, for example `... tools.check_delivery --set-aside "plan_feed/2027-03-01/2027/AZ/notes.txt"`. The path of a folder works too. Files that are in their place stay |

After each of them: `.\run.cmd run dag_plan_feed`.

**Case 3: loaded, and wrong.** The files were complete, but a price or deductible isn't right. Never change or remove files that were loaded, except with `job_take_back.py` for a wrong date (case 5): they are the proof of what we received. Ask the vendor for corrected, **complete** files per state and year. Give the folder a later date than the wrong
delivery: an older delivery is refused, and so is a date that already exists.

```powershell
docker compose --profile jobs run --rm --no-deps tools-job tools.check_delivery data/incoming/2027-03-08 --upload
.\run.cmd run dag_plan_feed
```

**Case 4: loaded, and stopped at the check on the cleaned plans** (`Too few plans`). See [plan_counts](#plan_counts).

**Case 5: loaded under a wrong date.** For example 2027-12-20 instead of 2026-12-20. The newest date wins, so every correction under its right date is refused as older, until that day has come. Is the date right, and only a price or a plan wrong? Then it is case 3.

**Ask the owner first.** This deletes rows in bronze and in the list of loaded files (`ops.loaded_file`). The files themselves move to `refused/`, so what we received can still be read. *(Untested on the full data)*

```powershell
docker compose --profile jobs run --rm --no-deps spark-job src/sources/plan_feed/job_take_back.py 2027-12-20
.\run.cmd run dag_plan_feed
# then the right delivery, in a folder with the right date
docker compose --profile jobs run --rm --no-deps tools-job tools.check_delivery data/incoming/2026-12-20 --upload
.\run.cmd run dag_plan_feed
```

- The first command takes back all states and years of that day. It refuses when one of them has a newer delivery, or while a job of this pipeline is running. If it breaks off, run it again: it finishes the work.
- The second builds silver and gold again from what is left. Until the last command has finished, people see the plans and prices of the delivery before.
- The check `plan_counts` has to pass, as always. If there are far fewer plans now, the owner has to accept that, as in [plan_counts](#plan_counts). The date in that command is the date of the delivery that counts now, not of the one you took back.
- What stays: lists that were frozen in the meantime, the history of plans in the reports (`snp_medical_plans`), and, until the right delivery is loaded, the plans of a state and year that had only this one.

Lists for people who have already decided are never changed, also not after a correction (decision 15). Were they made with wrong prices? Then write down which delivery it was, and tell the people who advise them.

**How you know it is fixed.** "Health plans and prices" and "Plan recommendations" end with success. Compare two plans with the vendor's file by eye: deductible, yearly maximum and one price. What was refused, and why:

```powershell
docker compose exec -T platform-db psql -U platform_admin -d ops -c "SELECT recorded_at::timestamp(0), table_name, reason, row_count, example FROM ops.rejected_rows ORDER BY id DESC LIMIT 10"
```

Refused prices "for a plan that is not in the plans file" are normal: 11 or 12 lines per delivery so far.

## Which code made this number?

**How you notice.** A number looks wrong, and you want to know whether it was made before or after a change in the code.

**What it means for the people who use the data.** Nothing yet. It is a question, not a repair.

**First look.** Every row says which run wrote it last (`_airflow_run_id`). The run log has the same text in `airflow_run_id`, and next to it the version of the code. Ask in `.\run.cmd sql`, with the table and the record you mean:

```sql
SELECT r.finished_at, r.code_version
FROM lakehouse.gold.employee e
JOIN platform.ops.job_run r
  ON r.airflow_run_id = e._airflow_run_id AND r.layer = 'gold' AND r.table_name = 'employee'
 AND e._updated_at BETWEEN r.started_at AND r.finished_at
WHERE e.id = '...';
```

The last condition is needed because the first load does every step several times in one run. The recommended lists have their moment in another column: for `gold.plan_recommendations`,
use `calculated_at` instead of `_updated_at`.

| `code_version` | Means |
|---|---|
| `1983e7b` | The last commit that had changed the code when the image was built. `git show 1983e7b` shows it |
| `1983e7b+changes` | That commit, and changes that weren't in git yet. Nobody can tell which |
| `unknown` | There was no git, or somebody built the image by hand, without `run.cmd` |
| empty | The row is from before 27 December 2026 |

No answer at all? Then a person started the job by hand, for example a rebuild: such a row has no run. Three tables never have one: `gold.expected_oop`, `gold.plan_pricing_zip` and `silver.plan_pricing_detailed`. In both cases, look for the last successful line of that table in `ops.job_run`.
For a report, `ops.dbt_result` has the version of every build.

**Fix.** Is the code to blame, and is it repaired? Then [rebuild the table](#rebuild-a-silver-or-gold-table): rows that were made before keep what the old code wrote.

**How you know it is fixed.** The number is right, and the newest line of that table in `ops.job_run` has the new version.

## Rebuild a silver or gold table

**How you notice.** Another section sent you here, or somebody changed a table by hand.

**What it means for the people who use the data.** They can go on working. A rebuild compares every record and writes only the ones that differ, in one step.

**First look.** Which kind of table is it?

| Table | How to rebuild |
|---|---|
| HR tables in silver and gold | The two commands below |
| `gold.plan_recommendations` | `.\run.cmd run dag_recommendations` updates every list that is still open. Decided lists are never calculated again |
| Reports | `.\run.cmd run dag_dbt_reports`. Never drop `reports_history.snp_medical_plans`: it remembers what the plans looked like earlier, and nothing can build it again |
| Plans, prices and expected cost | All together, with one command and a normal run. See [below](#plans-prices-and-expected-cost) |
| Bronze | Never. It is what the others are built from |

Look at the last changes of the table. The jobs write with `spark`. A change by `trino` in silver or gold was made by a person.

```powershell
.\run.cmd sql
```

```sql
SELECT snapshot_id, committed_at, operation, element_at(summary, 'engine-name') AS engine
FROM gold."employee$snapshots" ORDER BY committed_at DESC LIMIT 10;
```

(`q` leaves a long result, `exit` leaves the prompt.)

**Fix.** Make sure that no other job is running: in Airflow, switch off **HR data** and wait until nothing runs. Then, for one table at a time, first silver, then gold. **Always both:** gold doesn't notice by itself that silver was repaired.

```powershell
docker compose --profile jobs run --rm --no-deps spark-job src/sources/hr/job_silver_hr_scd2.py --rebuild employee
docker compose --profile jobs run --rm --no-deps spark-job src/sources/hr/job_gold_hr.py --rebuild employee
```

How many records did it change?

```powershell
docker compose exec -T platform-db psql -U platform_admin -d ops -c "SELECT layer, table_name, rows_inserted, rows_updated, rows_deleted, finished_at::timestamp(0) FROM ops.job_run WHERE table_name = 'employee' AND layer IN ('silver', 'gold') AND status = 'success' ORDER BY id DESC LIMIT 4"
```

That should be about the number of wrong records you knew of. Many more? Stop, and find out why. Switch **HR data** on again.

### Plans, prices and expected cost

These tables are built per state and year, and only from deliveries that are newer than the last one they took. So running `dag_plan_feed` again changes nothing. What helps depends on why you want to rebuild:

| Why | Do |
|---|---|
| The vendor's data was wrong | A corrected delivery replaces it: [case 3](#a-vendor-delivery-is-bad) |
| How often people need care, or what it costs, was wrong | Change `src/pipelines/expected_oop/assumptions.csv`, run `docker compose --profile jobs build spark-job` and `.\run.cmd run dag_plan_feed`. The job sees that the file changed, and calculates every plan again |
| How much a deductible, a copay or a network counts in the coverage score was wrong | Change `src/pipelines/plan_catalogue/score.csv`, then the same two commands. Every plan gets a new score, and the lists of who still has to choose follow |
| The last delivery failed the check `plan_counts` | Nothing. Silver is built again every night until the check passes |
| We repaired our own code, or somebody changed a table by hand | The steps here |

The first command makes the jobs forget what they have read, and the check forgets what it has passed. So gold waits until the tables as they are built now have passed the check. It refuses while one of the jobs is running. The second command is a normal run:

```powershell
docker compose --profile jobs run --rm --no-deps tools-job src.sources.plan_feed.rebuild
.\run.cmd run dag_plan_feed
```

Building everything again took about 4 minutes on 27 December. No plan and no benefit was different afterwards, and the ranking after it changed no list. The recommendations and reports follow by themselves.

It builds the three silver tables from bronze, checks them, and builds the four gold tables. Plans and benefits are compared, and only rows that differ are written. Prices and expected costs are replaced per state and year, each in one step. If the check fails, gold stays as it is, and silver is built again every night until it passes.
Afterwards the recommendations run as well, because a price may have changed.

### Going back to an older version

Iceberg keeps every version of the last 14 days, and at least five. You can look at one without changing anything, in the SQL prompt. This is the middle of the first load, with 9,301 employees instead of 10,000. Put in a moment of your own, in UTC:

```sql
SELECT count(*) FROM gold.employee FOR TIMESTAMP AS OF TIMESTAMP '2026-12-27 01:50:00 UTC';
```

Putting it back is the last resort, for example for a decided list that was damaged. **Ask first**: it undoes everything after that moment, and the jobs don't know that they have to do it again *(untested)*:

```sql
ALTER TABLE gold.plan_recommendations EXECUTE rollback_to_snapshot(1234567890);
```

**How you know it is fixed.** `.\run.cmd run dag_data_quality` ends with success.

## Resync after capture lost its place

**How you notice.** The log of capture says `Postgres deleted changes we had not read yet` or `There is no starting point`, or `wal_status` is `lost` in [The HR database is filling up](#the-hr-database-is-filling-up). Capture was away until more than 5 GB of changes were
waiting, or its bookmark in Postgres is gone. Other reasons for a resync: somebody emptied a table with `TRUNCATE`, there is a new table, or [a column changed](#a-column-in-the-hr-database-changed).

**Always after a restore or a move of the HR database.** Capture says `This is another HR database` or `was put back to an earlier moment` and reads nothing. Run the resync also when it says nothing: it can't always [see it](decisions.md#known-limits). The steps
for a planned move are in [`src/sources/hr/README.md`](../src/sources/hr/README.md#after-a-restore-or-a-move-of-the-hr-database).

**What it means for the people who use the data.** The current data will be right again. What happened in between is lost: a record that changed three times gets one new version, dated at the moment of the resync. So the allowance report can be wrong for months in that
period, if somebody moved or changed class. Write the period down.

**First look.** When did capture stop reading? See `last_event_at` in [HR changes are not coming in](#hr-changes-are-not-coming-in). That is the start of the gap.

**Fix.**

```powershell
.\run.cmd resync
```

It stops capture, makes a new bookmark in Postgres, copies all 28 tables as they were at exactly that moment, also the empty ones, starts capture, and runs `dag_hr_history`. Nothing is deleted from the history. For records that have disappeared, bronze gets a delete, also when their insert was
still waiting in a file. All changes from a resync carry the time of the resync: when something really happened in between is lost. Every resync also starts a new *generation*, a number at the front of the change number. So everything new sorts after everything
old, also when the database is on another server now.

`Another resync is still running`? Somebody started one before you. Wait until it is finished. If it stops halfway, run it again. Capture never starts from half a copy: it stays silent, and [HR changes are not coming in](#hr-changes-are-not-coming-in) goes on until a resync has finished.

**How you know it is fixed.** `.\run.cmd run dag_data_quality` ends with success, and `wal_status` is `reserved`. On 27 December we did it on the full platform, without anything being lost: 262,715 records were copied in 12 seconds, the whole command took
two and a half minutes, no row in silver or gold changed, and the comparison found 0 differences. The integration tests prove the harder cases on a small platform, also the move to another server.

## The disk is full

**How you notice.** Errors with `No space left on device`, services that stop again and again, or Windows warns you. For Docker's own disk, the email [The storage is nearly full](#the-storage-is-nearly-full) comes before that.

**What it means for the people who use the data.** Updates stop. What is stored stays correct: a job that can't finish changes nothing.

**First look.**

| Where | How |
|---|---|
| All of Docker | `docker system df` |
| The lakehouse | "Storage used" on the page System |
| The databases | "Size of the databases" on the page System |
| Changes that are waiting in the HR database (at most 5 GB) | [The HR database is filling up](#the-hr-database-is-filling-up) |
| Copies of images | The folder `images\`, if you ever used `.\run.cmd save-images` (about 5 GB) |
| Backups | The folder `backups\`. Each one is a complete copy, and none is ever removed by itself |

**Fix.** From harmless to careful:

1. Make room on the Windows disk outside this project.
2. `docker builder prune` and `docker image prune`. They remove leftovers of builds, also those of your other projects. The next build takes longer. Nothing else is lost.
3. Clean the tables: `.\run.cmd run dag_iceberg_maintenance`. It needs some room itself to work.
4. Keep old table versions for a shorter time. **Ask first**: you can't go back to them afterwards.

   ```powershell
   docker compose --profile jobs run --rm --no-deps spark-job src/maintenance/job_iceberg_maintenance.py --keep-days 3
   ```

Never use "Clean / Purge data" or `docker volume prune` for this. They delete data, also of other projects. Don't delete anything from the bucket `landing`: everything can be built again from there, and nothing else can replace it.

On Windows, Docker keeps everything in one large file that doesn't shrink by itself. After a clean-up, the room is free for Docker, but Windows may not see it.

What grows without limit: the landing files, the list of loaded files (`ops.loaded_file`), and Airflow's logs and list of runs. Never shorten the list of loaded files: a file that isn't on it is loaded again.

**How you know it is fixed.** `.\run.cmd status` shows every service, and `.\run.cmd run dag_hr_history` ends with success.

## The laptop slept

**How you notice.** The page Overview says that data is old. Maybe there is an email "Data is getting old".

**What it means for the people who use the data.** Nothing is lost. The data is as old as the sleep was long.

**First look.** `.\run.cmd status`. After a restart of Windows, Docker Desktop has to be running first. The services then start by themselves.

**Fix.** Usually nothing. Capture continues, and Airflow makes up for the newest missed run, not for all of them. That is enough, because it reads everything that is new. Wait 10 minutes, or don't wait: `.\run.cmd run dag_hr_history`.

| After | Also do |
|---|---|
| A night | Nothing. The nightly plans and the accuracy check run when the laptop is back |
| More than 6 hours | If the reports started before the first HR update, they refused: HR data that old would say something wrong about today. `.\run.cmd run dag_hr_history`, then `.\run.cmd run dag_dbt_reports` |
| A run was busy when the laptop went off | It becomes `Stopped without a report`. The next run does its work |

**How you know it is fixed.** "Is everything up to date?" on the page Overview is green.

## Forgotten password

**How you notice.** Grafana, Airflow or MinIO doesn't let you in.

**What it means for the people who use the data.** Nothing.

**First look.** The user names are in `.\run.cmd status`. The passwords are in the file `.env` in the project folder. Open it yourself in an editor. Never paste it into a chat or ticket.

| To log in to | Line in `.env` |
|---|---|
| Grafana, user `admin` | `GRAFANA_ADMIN_PASSWORD` |
| Airflow, user `admin` | `AIRFLOW_ADMIN_PASSWORD` |
| MinIO, user `lakehouse` | `MINIO_ROOT_PASSWORD` |

**Fix.**

| Problem | Do |
|---|---|
| Airflow refuses the password from the file | `.\run.cmd up` writes it to Airflow again |
| Grafana refuses it | Somebody changed it in Grafana, or in the file after the first start. Grafana only reads the file once. Give it the password of the file: step 5 [below](#change-a-password) |
| You want another password | [Change a password](#change-a-password). Not by editing the file alone: the databases keep the old one, and nothing can connect any more |
| `.env` is gone, but the data is still there | Put the old file back, from a copy. `.\run.cmd up` refuses to make new passwords as long as the databases exist, because those keep the old ones. A [backup](#make-a-backup-and-put-it-back) doesn't help: `.env` isn't in it, on purpose. Without a copy: [Start completely clean](#start-completely-clean) |

**How you know it is fixed.** You are in.

### Change a password

For example because somebody left who knew it, or because it was seen by the wrong person. The platform is off for some minutes. Nothing is lost.

| Line in `.env` | Steps |
|---|---|
| The eight that end in `_DB_PASSWORD` | All but step 5 |
| `MINIO_ROOT_PASSWORD`, `AIRFLOW_ADMIN_PASSWORD`, `AIRFLOW_SECRET_KEY`, `AIRFLOW_JWT_SECRET` | 1, 2, 4 and 6. These are read at every start |
| `GRAFANA_ADMIN_PASSWORD` | 1, 2, 4, 5 and 6 |
| `PII_HASH_KEY` | **Never change it.** It turns social security numbers and the tax numbers of employers into codes. With another key all codes are different, and every one of those people and employers would look changed |
| `AIRFLOW_FERNET_KEY` | Leave it. Airflow needs it to read what it has encrypted, and it must have a special form |

The steps are *(untested)*. [Make a backup](#make-a-backup-and-put-it-back) first.

1. `.\run.cmd down`.
2. Open `.env` in an editor, and replace the value after the `=`. Take a long one, 30 characters or more, from a password manager. Only letters, digits, `-` and `_`: some of them become part of an address. **Type it nowhere else**, not in a chat, a ticket or a
   command, and never ask anybody to send you one.
3. Give the databases their new passwords, with the first block below. They read them from the file themselves, so nothing is shown and nothing has to be typed. Always run all of it: a password that didn't change stays the same. It answers `ALTER ROLE` nine times.
4. `.\run.cmd up`.
5. Only for Grafana, which reads the file once and never again: the second block below.
6. Replace the copy of `.env` that you keep somewhere else. Older backups still work: none of these passwords is in them.

Step 3:

```powershell
docker compose up -d --wait source-db platform-db
@'
\getenv admin POSTGRES_PASSWORD
\getenv airflow AIRFLOW_DB_PASSWORD
\getenv catalog CATALOG_DB_PASSWORD
\getenv ops OPS_DB_PASSWORD
\getenv reader READER_DB_PASSWORD
ALTER ROLE platform_admin PASSWORD :'admin';
ALTER ROLE airflow PASSWORD :'airflow';
ALTER ROLE catalog PASSWORD :'catalog';
ALTER ROLE ops PASSWORD :'ops';
ALTER ROLE reader PASSWORD :'reader';
'@ | docker compose exec -T platform-db psql -U platform_admin -d postgres -v ON_ERROR_STOP=1
@'
\getenv admin POSTGRES_PASSWORD
\getenv capture CAPTURE_DB_PASSWORD
\getenv publisher PUBLISHER_DB_PASSWORD
\getenv monitor READER_DB_PASSWORD
ALTER ROLE hr_admin PASSWORD :'admin';
ALTER ROLE capture PASSWORD :'capture';
ALTER ROLE publisher PASSWORD :'publisher';
ALTER ROLE monitor PASSWORD :'monitor';
'@ | docker compose exec -T source-db psql -U hr_admin -d hr_app -v ON_ERROR_STOP=1
```

Step 5:

```powershell
docker compose exec grafana sh -c 'printf %s $GF_SECURITY_ADMIN_PASSWORD | grafana cli admin reset-admin-password --password-from-stdin'
```

**How you know it is fixed.** `.\run.cmd run dag_data_quality` and `.\run.cmd run dag_recommendations` end with success. Together they use the logins of the jobs. "Services" on the page System is green, and [HR changes are not coming in](#hr-changes-are-not-coming-in) stays quiet.

## Make a backup, and put it back

**How you notice.** Somebody is going to try something that can damage data, or something is damaged and can't be [rebuilt](#rebuild-a-silver-or-gold-table).

**What it means for the people who use the data.** During a backup: nothing. No changes are read and no updates start in that time, and afterwards everything catches up. After putting one back: everything
is as it was at the moment of the backup. What people did in the HR application since then is gone, because that database is replaced as well.

**First look.** Which backups are there? Look into the folder `backups\`. Each has a folder named after its date and time, for example `2026-12-27_091500`.

**Make one.**

```powershell
.\run.cmd backup
```

It refuses while a job is running, and says which one. Then it stops capture and the scheduler, copies, reads the whole copy once to be sure, and starts both again. If something fails, it leaves no half copy behind.

| In it | Not in it |
|---|---|
| Four databases: HR application, run log, list of tables, Airflow | `.env`, with all passwords and `PII_HASH_KEY` |
| All files: what arrived, and all tables with their older versions | The measurements in Prometheus, the log files of Airflow, the mailbox |
| `about.txt`, which says the same as this table | What somebody changed in Grafana by hand |
| | The program, which is in git, and the images (`.\run.cmd save-images`) |

- **Copy the folder to another disk.** On the same disk it helps against mistakes, not against a broken disk.
- **Keep it as safe as the HR database itself.** It has personal data that anybody can read: names, salaries, and the social security numbers of the HR application, which are codes only in the lakehouse. Git ignores the folder.
- **Keep a copy of `.env` somewhere else, apart from the backups.** None of the platform's passwords is in a backup. And without its `PII_HASH_KEY` a backup is of no use: every personal number would get another code. So a restore with another key is refused.

**Put one back.** **Ask first**: it replaces everything the platform has now. Is that worth keeping? Then make a backup of it first.

```powershell
.\run.cmd restore 2026-12-27_091500      # asks you to type RESTORE
```

Give the name of a folder in `backups\`, or the path of a copy on another disk. It refuses while a job is running; `-Force` stops that job first. It always asks, also with `-Force`.

Before it changes anything, it looks whether the backup is complete and can be read, and whether `.env` has the right key. Then it replaces the four databases and all files, starts the platform, and makes a
[new full copy](#resync-after-capture-lost-its-place) of the HR database: a backup can't contain the place where capture was in the log. Did it stop halfway? Solve the cause and run it again.

**What is proven.** `.\run.cmd test restore` makes a backup of the small test platform (four services) and puts it back, once with nothing there and once over a running one: every table and file was the same, new changes arrived afterwards, and no file of the vendor was loaded twice. `.\run.cmd restore` on the whole platform, with all its services, hasn't been tried yet.

**How you know it is fixed.** The command ends with `finished: success`, from the update of the HR data. The proof: `.\run.cmd run dag_data_quality`.

## Upgrade a part that holds data

**How you notice.** The skill `review-dependencies` names a newer version, or a hole in the one we have. This section is for the parts that keep something on the disk. For the others, such as Trino, dbt or the mailbox, part B of that skill is enough.

**What it means for the people who use the data.** The pages are away for some minutes. Going back later is the expensive part: it puts everything back to the moment of the backup, and what people did in the HR application since then is gone. So compare at once, and decide on the same day.

**First look.** Which trap does this part have?

| Part | Its version is in | Trap |
|---|---|---|
| Postgres, same first number (16.16 to 16.17) | `docker/source-db/Dockerfile`, and twice in `docker-compose.yml` | None that we know. The data folder stays the same |
| Postgres, another first number (16 to 17) | The same places. The package `postgresql-16-wal2json` has the number in its name, too | **A data folder of 16 doesn't open in 17**, and the databases don't start. The data has to move as dumps: see below. From 18 on, the image also wants its folder in another place: read its page first |
| Airflow | Twice in `docker/airflow/Dockerfile` | At `.\run.cmd up`, the new version changes Airflow's own tables. The old one can't work with those any more. So **the way back needs the backup** |
| Spark, Iceberg, the list of tables | `docker/spark/Dockerfile`, `docker/catalog/Dockerfile` | The new version writes the tables from the first run on. We keep them in format 2 (`src/utils/merge.py`). Don't change that at the same time |
| Grafana | `docker/grafana/Dockerfile` | It changes its own small database, which is **not** in the backup. It holds nothing that the project needs: the pages and alerts are files. Our look is made for exactly this version, so look at every page afterwards |
| File storage (MinIO) | `docker-compose.yml` | There is no newer image of this kind. In a backup, the files are as MinIO keeps them on the disk, so another product can't read them. Copied over the network instead, a file can get another checksum, and the next run refuses such files of the vendor (`now has other content`). That move is a project of its own |

**Fix.** Each step is a command that the project uses, but nobody has done a whole upgrade this way yet *(untested)*.

1. `.\run.cmd run dag_data_quality` has to end with success. What is wrong before the upgrade isn't the upgrade's fault.
2. **`.\run.cmd backup`**, before you change anything. Copy the folder to another disk.
3. Change the version, on a branch of its own, and only this one part. Try it: `.\run.cmd test unit dags integration restore`. That uses a small platform of its own; yours goes on with the old version.
4. `.\run.cmd up`. For Postgres with another first number, take the steps below instead.
5. Compare: `.\run.cmd run dag_hr_history`, then `.\run.cmd run dag_data_quality`, which compares every record with the HR database. Then look at the page Overview.

**Postgres with another first number,** instead of step 4. **Ask first**: this deletes the data folders of both databases, and then the backup is the only copy.

```powershell
.\run.cmd down
docker compose build source-db
docker volume rm benefits-lakehouse_source-db benefits-lakehouse_platform-db
.\run.cmd restore 2026-12-27_091500      # the backup of step 2
```

`restore` starts two empty databases of the new version, fills them from the dumps, and starts everything else. The test `restore` proves that this works with empty databases of the same version.

**Going back.**

| Part | Do |
|---|---|
| Airflow, Spark, Iceberg, the list of tables | Put the old version back in the file, then `.\run.cmd restore` with the backup of step 2. **Ask first**: everything since then is gone |
| Postgres, same first number | Put the old version back, then `.\run.cmd up`. Nothing is lost |
| Postgres, another first number | Put the old version back, then the four commands above again. **Ask first** |
| Grafana | Put the old version back, then `.\run.cmd up`. Doesn't it start? `docker compose rm -sf grafana`, `docker volume rm benefits-lakehouse_grafana`, and `up` again. Only what somebody changed by hand in Grafana is lost |

**How you know it is fixed.** Step 5 ends with success, and no alert comes within the next hour, when the first update has run by itself.

## Start completely clean

**How you notice.** `.env` is lost, the test data has to change, or you want to show the project from zero. A first load that failed halfway doesn't need this.

**What it means for the people who use the data.** Everything is gone: tables, files, run log, history of the dashboards, and every change you made after the first load. **Ask first.** The Excel workbooks, the images and `.env` stay, so the result is the same data as
the first time.

**First look.** Is it really necessary? One wrong table is a [rebuild](#rebuild-a-silver-or-gold-table), and a lost place is a [resync](#resync-after-capture-lost-its-place). Only running `load-history` again doesn't help: once the first load has finished, the command refuses. Did the first load stop
halfway? Then solve the cause and run `load-history` again. Every step continues where it stopped. Is there a backup from before the trouble? Then [put that back](#make-a-backup-and-put-it-back). And if you may need today's data later, make one now.

**Fix.**

```powershell
.\run.cmd reset          # asks you to type DELETE
.\run.cmd up
.\run.cmd load-history   # about 23 minutes
```

- `reset` refuses while a job is running. `-Force` stops that job, and it still asks.
- If you lost `.env`, or want new passwords: remove the old file after `reset` and before `up`.
- If the program that makes the test data has changed: `.\run.cmd data` after `up`. Otherwise `load-history` takes the workbooks that are there.

**How you know it is fixed.** `load-history` ends with `finished: success`. A few minutes later the reports are ready, and the page Overview shows figures. The proof: `.\run.cmd run dag_data_quality`.

---

## Practise

`.\run.cmd drill start` changes a name in gold, stops capture and stops the scheduler. The alerts should arrive at http://localhost:8025 within 10 minutes. `.\run.cmd drill status` shows what they say, and `.\run.cmd drill recover` repairs everything. Don't do this just before you show the project
to somebody.

This is how it went on 27 December:

| Email | Arrived |
|---|---|
| Our numbers are not right, An update failed | within a minute after the comparison had failed |
| Updates have stopped | just under 6 minutes after the scheduler was stopped |
| HR changes are not coming in | 7 and a half minutes after capture was stopped |
| Four times "Solved" | 1.5 and 3 minutes after the two services had started again. The other two about 5 minutes after the good comparison |

`drill recover` took a little over 6 minutes, because the hourly update came in between.

## Once a year

Two files need lines for the next plan year. The skill `load-plan-year` has the steps. The owner decides about the first one.

| File | Ends with | When | Who reminds you |
|---|---|---|---|
| `src/pipelines/expected_oop/assumptions.csv`: how often people need care, and what it costs | 2027 | Before the first delivery for plan year 2028 is loaded | **Nobody.** The job stops on purpose at a year without assumptions (`assumptions.csv has no usage and prices for ...`), and that delivery reaches nobody until the lines are there. Nothing warns before that |
| `dbt/seeds/affordability_threshold_by_year.csv`: the percentage of the IRS | 2027 | When the IRS has published it, between July and September | The dbt test `assert_next_years_percentage_is_known` warns from 1 October 2027 on, as long as the line for 2028 is missing |
