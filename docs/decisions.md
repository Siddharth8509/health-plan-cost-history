# Why it is built this way

One entry per decision that somebody could reasonably have made differently: what was decided, why, and what it costs.

## Architecture

### 1. Iceberg tables instead of plain Parquet files
**Why:** history needs updates to existing rows, all or nothing, while others read. Iceberg gives that, plus old versions for repair and a
schema that can change. **Cost:** tables need care, so there is a weekly maintenance DAG.

### 2. Two engines: Spark writes, Trino reads
**Why:** building history and joining millions of prices is Spark's work. Short questions, dbt and Grafana want answers in a second, and Trino
does that. Both use the same catalog and tables. It is also the split that AWS has (Glue or EMR, and Athena). **Cost:** 3.25 GB of memory for
Trino. DuckDB would be smaller, but is further away from Athena, which is made from Trino.

### 3. One container per job
**Why:** Airflow only says what has to run. A job gets its own memory limit, leaves nothing behind, and runs the same code everywhere. Between
jobs, no memory is in use. **Cost:** about eight seconds for a container and Spark to start.

### 4. Airflow talks to Docker through a proxy
**Why:** the Docker socket gives full control over the computer, so no program of ours holds it. The proxy lets through only what concerns containers
and images. **That alone isn't enough:** who can start a container can also start one that reads the whole computer. So the proxy stands in a
network of its own, without a way out, and only the scheduler can reach it. **Cost:** one tiny extra container, and the scheduler has to be trusted.

### 5. Code is built into the images
**Why:** a job runs what was built last, not what somebody is typing at that moment. **What it doesn't do:** make sure that it was tested.
`run.cmd up` builds the folder as it is, also with half-finished work in it. So do `run.cmd test dbt` and a build by hand, for the images they need.
**What helps:** the images with our code (Spark, dbt, tools, Airflow) know their version, and the run log keeps it with every step and every dbt
result (column `code_version`). It is the last commit that changed the code, with `+changes` if the folder was different from it. So a number leads back
to the code that made it. It doesn't say what those changes were, or whether anybody ran the tests: the commit hook runs a part of them,
and it can be skipped. `unknown` means that there was no git, or that the image was built without `run.cmd`. **Cost:** a rebuild after every
change, about ten seconds.

### 6. No streaming platform
**Why:** compliance and enrollment need data of the last hour, not of the last second. Files are simpler to inspect, repeat and repair than a
queue. **Would change if** somebody needed an answer within seconds.

### 6a. The HR database has the complete original schema
**Why:** a smaller one would hide the hard parts. So all 28 tables are here, with every column, key and index, and data in each. Dates are text (`YYYY-MM-DD`), as in the original; dbt
turns them into dates. **Different:** a few names that contained a brand, such as `partner_agency_id`, and two foreign keys to tables that we don't have
(`plan_exclusion_filter_set_id` and `benefit.carrier_id`). **Cost:** many columns that no report uses, also sensitive ones.

## Change history

### 7. Read the database log, don't compare copies
**Why:** comparing yesterday's copy with today's misses everything that changed twice, and every deleted row that came back. The log
has every change, in order. **Cost:** a service that always runs, and a database that keeps its log until we have read it.

### 8. Store first, confirm later
**Why:** Postgres may only forget a change when our file is safe. A crash in between sends a change twice, and the change number makes that
harmless. The opposite order loses changes, and nobody notices.

### 9. Order by log position, not by time
**Why:** clocks jump, and two changes can carry the same millisecond. The position in the log is what the database itself uses. **Cost:** a position means something
on one server only. After a move or a restore the database counts from another place, so capture refuses to go on until somebody has made a new full copy (`run.cmd resync`).
Every resync starts a new generation. That is a number in front of the position, so whatever comes after a resync sorts after everything before it.

### 10. Rebuild the whole timeline of a changed record
**Why:** closing the last version and adding a new one is fast, but wrong when a change arrives late. Rebuilding gives the same result however often
and in whichever order files arrive. **Cost:** more reading. With a few hundred changed records an hour, it doesn't matter.

### 11. Compare every table with the source, every day
**Why:** a pipeline can run without errors and still be wrong. The comparison reads Postgres by another route than the pipeline, so both can't
make the same mistake. The application's own change log checks the history as well, and once a day the rules of the history are checked for every
table. One column is left out: `updated_at`, because a save that changes nothing else makes no new version. **Cost:** about half a minute a day.

### 11a. When the daily comparison fails, an alert goes out and nothing stops
**Why:** the comparison looks at 28 tables. One wrong record in a small table shouldn't hold back the recommendations and reports of everybody. So the alert "Our numbers are not right" names the
table, a person decides, and all pipelines go on. **It is different for the history check:** if a history has a gap or an overlap (`scd2_valid`), the HR data stops before gold, and the reports stop
as well. One of them looks back into the history, and nobody would see the mistake there. **Cost:** until somebody has read the alert, a report can contain the wrong record.

### 12. Personal numbers never reach storage
**Why:** what isn't stored can't leak. A keyed code still tells whether two records have the same number. The tax numbers of employers get a code as
well: the owner of a small company may use their own social security number for it. **Cost:** nobody can get the number from here. That is the
purpose. Names, addresses and pay do stay readable, because the pipelines need them. **When the application adds a column:** until somebody has
looked at it, whatever looks like such a number in it becomes a code (`src/sources/hr/personal.py`). One value too many as a code is put right by a
resync. A readable number in the lakehouse can't be taken back.

## Recommendations

### 13. Expected cost per kind of household, not per household
**Why:** 209 combinations of people and care levels cover everybody, and the result can be calculated once per delivery of plans. A new household gets a
list without calculating anything. **Cost:** averages. For somebody who needs little care, the height of the deductible hardly counts. The
specification says so.

### 14. Points by place, not by dollars
**Why:** one plan at three times the price would push all others together at the top. Comparing places doesn't have that problem.

### 15. A decided list is frozen
**Why:** "did people follow our advice?" can only be answered with the advice they saw. A list freezes when somebody decides, or at midnight after
the last day of the window. **Cost:** the ranking has to run every day, also when no data changed.

### 16. Refuse to publish a list that shrank
**Why:** an empty table in the application is worse than one from yesterday. The ranking stops, too, when more than 30% of the enrollments of a
plan year are gone at once: that is a mistake in the data much more often than a decision. **What helps:** if it is right, a person accepts it with
their name (`losses.py`). It counts once, for one plan year. Nobody can accept that there is nothing to publish. With fewer than ten people in a year
the rule doesn't count, because one of three is already a third.

### 17. Benefit text that isn't understood is marked
**Why:** a guess looks like a fact three tables later. The check of a delivery counts the texts we don't understand, and shows the most common one.

### 17a. A delivery is checked before anything of it is used
**Why:** a file replaces everything the vendor said before, so a file that was cut off looks like plans that were withdrawn. The files of a day are checked
together before the first row is loaded, and the cleaned plans once more before gold changes. Until both pass, people keep the last good plans.
**A real loss needs a person's yes, with their name.** Insurers do leave a state sometimes, and a program can't tell that from a mistake. The yes counts once.
**Cost:** one bad state holds up the others of that day, and somebody has to act.

## Reports

### 18. dbt for reports, Spark for the pipelines
**Why:** business rules change often and are read by people who know SQL. Moving data and building history is programming. **Rule:** a calculation
exists once, either in gold or in dbt.

### 19. A dbt snapshot for plans, although we have our own history
**Why:** the vendor replaces files and says nothing about what changed. The snapshot remembers what we told people. HR tables don't need one, because
silver has every change.

**It isn't the only way.** Bronze keeps every delivery, so the versions of a plan could be worked out from there, as silver does for HR data. I use a dbt snapshot to track changes with a small amount of configuration. **Cost:** a snapshot is a table that remembers. It sees only what is there at the moment it runs, and if it gets lost, a normal run can't build it again. Three tests
guard it. `assert_corrections_are_remembered` compares it with the deliveries in bronze, and `assert_we_know_what_people_saw` with what the application showed when somebody chose. `assert_the_snapshot_follows_our_repairs` checks that a repair of our own reading also reaches the snapshot.

### 20. Test companies are excluded in two ways
**Why:** most of them have a flag in the application. One doesn't, as happens in real systems. So the seed `demo_employers.csv` lists them by name as well.

### 21. The affordability percentage is a seed
**Why:** the tax authority publishes a new one every year. It is a fact with a source, not code. For 2026 it is 9.96% (Rev. Proc. 2025-25), for 2027
10.22% (Rev. Proc. 2026-26).

### 21a. Affordability uses the rate of pay
**Why:** nobody tells an employer what the rest of a household earns, so the law allows other measures. Ours is the rate of pay: for full-time staff paid by the
hour, 130 hours times the hourly rate, although a normal month has 173. The offer has to be affordable in a short month too. **Only full-time staff of
a large employer can cost a fine.** The report says so per row (`can_be_fined`), and still shows the answer for everybody else, because it decides whether
they can get tax credits. **Cost:** a stricter answer than the real pay would give.

### 21b. Reports are built aside, and published after every test has passed
**Why:** dbt replaces a table first and tests it afterwards. A wrong report would be online until somebody repairs it. So dbt works in the schema
`reports_build`, keeps its snapshot in `reports_history`, and only after a build without an error are the reports copied to `reports`, and the totals to Grafana.
**Cost:** each report exists twice, and one failed test holds back all reports, also the good ones.

## Operations

### 22. The run log is a set of ordinary tables
**Why:** what happened, how many rows and what was refused are questions for SQL. Grafana, dbt freshness checks and people read the same
rows. Prometheus only holds what is really a measurement, such as memory.

### 23. Dashboards are written by a program
**Why:** thousands of lines of JSON can't be reviewed. `tools/dashboards/` can, and it keeps colours, units and layout the same.

### 23a. Dashboards speak the language of the people who read them
**Why:** "job_silver_hr_scd2, layer silver" means nothing to an account manager, and little to a colleague at 3 a.m. Every technical name has a
name in words (table `ops.label`), every page starts with one sentence that sums it up, and three of the six pages show business figures.
dbt works those out and copies the totals to Postgres, so a page opens in milliseconds and Grafana never sees a person.
**Cost:** Grafana's look is changed with our own style sheet, in an image of our own. After an update of Grafana, look at the pages. If a
style no longer fits, that part looks like normal Grafana again; nothing breaks.

### 23b. A dashboard must be usable, not only readable
**Why:** a figure raises the next question: which company, since when, what do I do about it? So a card leads to the place with the details, a company in a list
opens the page about that company, and the plan year and company you chose stay chosen on the next page. **Cost:** links can break without anybody
noticing, so a test checks that each one leads to a page and a card that exist.

### 24. Alerts go to a mailbox on the laptop
**Why:** an alert you can't see arriving isn't tested. Nothing leaves the computer. One line changes it to a real address.

### 25. Tests run in containers
**Why:** the same versions as the real jobs, and nothing to install. Windows can also block programs without a signature, such as `pytest.exe`; in a container that doesn't matter. **Cost:** the first build takes some minutes.

### 26. One Spark job at a time
**Why:** the laptop should stay usable. The pool `spark` in Airflow has one slot, and **every job relies on that**. When a scheduler is killed, the container
it started runs on, and the next scheduler doesn't know it. So before a job starts, it removes any other job container of this platform: with one slot,
that can only be such a lost one. Otherwise two jobs would write to the same table, with 5 GB each. What you start by hand isn't touched. Tried on the
real platform on 27 December 2026: the scheduler was killed in the middle of a job, never more than one job ran, and all checks passed.
**Cost:** with a second slot, jobs would stop each other, also on a larger machine. Whoever wants two at a time must first change `stop_lost_jobs` in
`src/dags/helpers/jobs.py`.

### 27. Object storage from an archive
**Why:** MinIO stopped publishing images for its community edition. The last archived build is pinned and can be kept with `run.cmd save-images`.
**Would change** in production: use S3 or another maintained S3-compatible server.

### 27a. Two parts are made for tests, and we know it
**Which:** the list of tables runs on `apache/iceberg-rest-fixture`, which the Iceberg project makes for its own tests. Airflow uses its *Simple Auth Manager*, which its makers call
"[intended for development and testing only](https://airflow.apache.org/docs/apache-airflow/stable/security/security_model.html)". **Why:** both work without any setup, and on this laptop nobody else can reach them.
The list itself is safe: it is kept in Postgres, not in the throwaway file that the image would use. **Cost:** the catalog has no login, and Airflow has one user with a password in a file. **Would change** as soon as a second
person uses it: a catalog for daily use (Apache Polaris on a server, the Glue Data Catalog on AWS), and Airflow's FAB or Keycloak auth manager. See [aws-and-vm.md](aws-and-vm.md#one-server).

### 27b. Spark reads our tables with the ordinary reader
**Why:** Iceberg also has a fast reader for Spark, but in version 1.11 it has a mistake. When Trino wrote a file, and a piece of a text column in it has no value at all, that reader stops with
"Index 0 out of bounds for length 0". We found it on 27 December, when the weekly clean-up ran on full tables for the first time. One row of `gold.employee`, corrected in the SQL prompt, would
have been enough to stop the hourly update as well. So `docker/spark/spark-defaults.conf` turns the fast reader off. **Cost:** about a second more for the largest table (6.6 million rows).
**Would change** when Iceberg has repaired it. After an update, take the setting out, build the images again, and see whether `tests/utils/unit/test_files_of_trino.py` passes.

### 28. One time zone decides what "today" is
**Why:** all moments are stored in UTC, but a deadline is a day, and a day begins where the employers are. Most people choose a plan in the evening. In UTC
it is the next day by then, and somebody who was in time would seem to be late. So the ranking, the reports and the dashboards all use `America/Chicago`.
**Cost:** it is written down in two places, `src/utils/settings.py` for Python and `dbt/dbt_project.yml` for dbt. Employers in several time zones would
need one per employer.

### 29. A change is announced from what is stored, not from what a job remembers
**Why:** when gold has changed, the next DAG has to start. A job that wrote its rows and then failed finds nothing left to do in the second attempt and
reports "0 rows", so nobody would hear of the change. Now two notes in the database are compared: how far gold is, and how far the last announcement
went. **Cost:** now and then a DAG starts once too often. That does no harm.

### 30. Regression tests

I add a test when I fix a calculation. For example, an earlier pricing rule applied the non-smoker rate to smokers. A test with two otherwise identical people makes this kind of mistake easy to spot. See [examples](review-findings.md).

## Known limits

| Limit | Consequence |
|---|---|
| Everything is on one disk, and nothing is copied by itself | `run.cmd backup` makes a copy when somebody runs it, on the same disk. Whoever loses the disk loses both, unless the folder was copied to another one. See `docs/aws-and-vm.md` for what a server needs |
| No login for Trino and the list of tables | They only listen on this computer, or inside Docker. A server needs access control |
| Sensitive fields are copied to every layer, although no report uses them | Pregnancy, disability, citizenship, medicines and chosen doctors are readable in bronze, silver and gold. The original schema is kept complete here. A real installation should leave them out at capture |
| `TRUNCATE` in the source isn't captured | It is reported as refused, and the daily comparison fails. `run.cmd resync` repairs it, also when the table is still empty |
| A new column with a default value isn't in the log for rows that exist already | It stays empty for them, and the daily comparison fails. `run.cmd resync` repairs it |
| A personal number in a new column isn't always recognised | In a column of numbers with a name that says nothing, it is stored readable, because nine digits can just as well be an amount. So is one that somebody wrote in an unusual form, such as `6661 23456`. The daily check `known_columns` only reports the column |
| A resync knows only the end result | What happened while nobody was reading the log, and when, is lost |
| Capture can miss that the disk of the HR database was put back | It compares the end of the log with how far it had read. If the log has grown past that place before capture looks, new changes get numbers that older ones already have, and the history is wrong without an error. So always run `run.cmd resync` after a restore, also when nothing complains |
| A correction by the vendor counts only with a new date | If the vendor corrects a plan and forgets to change `vendor_updated_at`, the old value is overwritten, and the enrollment report marks nobody for a call |
| The history can be loaded once | A second `run.cmd load-history` is refused. Start again with `run.cmd reset` |
| Usage numbers behind the expected costs are invented | The order of plans is realistic, the amounts are not advice |
