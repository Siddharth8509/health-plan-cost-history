# Pipeline 1: every change becomes history

This document explains how a change in the HR application becomes history that nobody can lose or overwrite. It follows one real record from
the running system through every step. The rules in short form, and the list of files, are in
[`src/sources/hr/README.md`](../src/sources/hr/README.md). The reasons behind the choices are in [`decisions.md`](decisions.md), numbers 6 to 12 and 29.

All numbers come from the running system on 27 December 2026 (UTC), right after the first load, unless it says something else. The people are invented.

## The problem

The HR application stores only how things are **now**. When Theresa B. moved from Arizona to Ohio, the old address was overwritten. For the
application that is fine. For us it isn't:

- The law asks, for every month, whether the employer's allowance was high enough **at the address where the employee lived that month**.
- An employer asks which class somebody was in on the day they enrolled.
- Somebody asks why a report shows a different number than last week.

A nightly copy of the database can't answer that. It misses everything that changed twice in a day, and every row that was added and
deleted between two copies. So we read the database's own log instead. Postgres writes every change to that log before it does anything else, in order.

## The path of a change

```mermaid
flowchart TD
    app[(HR application<br/>Postgres, 28 tables)] -->|write-ahead log| slot[Replication slot<br/>lakehouse_capture]
    slot --> cap[Capture service<br/>always running]
    cap -->|one file per table,<br/>every 10 seconds if anything changed| land[/Change files<br/>MinIO, bucket landing/]
    land -->|hourly at :05| bronze[(bronze<br/>every event, as it arrived)]
    bronze --> silver[(silver<br/>every version, SCD2)]
    silver --> check{Is the history<br/>correct? 8 rules}
    check -->|no| stop[Run fails.<br/>Gold stays as it was]
    check -->|yes| gold[(gold<br/>the current row)]
    gold -.->|every morning, by another route| compare{Equal to<br/>Postgres?}
    app -.-> compare
    gold --> next[Recommendations and reports]
```

| Step | Code | What it does, and why |
|---|---|---|
| Log and slot | `ddl/schema.sql`, `docker-compose.yml` | The slot is Postgres' bookmark for one reader. Postgres keeps its log until that reader says "I have it", up to 5 GB. Every table has `REPLICA IDENTITY FULL`, so an update or delete carries the complete old row |
| Capture | `capture/service.py` | Reads the log as JSON (plugin `wal2json`), collects changes in memory and writes one Parquet file per table. It plays the role that AWS DMS plays in the cloud. The file layout is modelled on that of DMS; [the differences](aws-and-vm.md) are listed |
| Bronze | `job_bronze_hr.py` | Adds each new file once. Never changes or removes a row. Adds where the row came from (`_source_file`) and in which run (`_batch_id`). Refuses a file in which a column got another type, if something would get lost |
| Silver | `job_silver_hr_scd2.py` | Turns events into versions with a start and an end |
| Check | `src/quality/job_check_scd2.py` | Eight rules, for example: no two active versions, no gap, no overlap. One broken version stops the run here. Every hour the tables with new versions, once a day all of them |
| Gold | `job_gold_hr.py` | The active version of every record that still exists |
| Comparison | `src/quality/job_compare_source.py` | Every morning at 05:40: is gold equal to Postgres, row by row? It compares every column except `updated_at` (see [below](#everything-runs-and-the-result-is-wrong)) |

The four jobs in the middle are the Airflow DAG `dag_hr_history`. A table without news is skipped.

At the end the DAG tells Airflow that gold has changed, and that starts the recommendations. It doesn't rely on what the jobs of this run remember. It compares two
notes in the database: up to where gold was filled, and up to where that was announced. If a run fails between the two, the next one still announces the change.

## Two ideas that make it safe

### Store first, confirm later

```mermaid
sequenceDiagram
    participant P as Postgres
    participant C as Capture
    participant M as MinIO
    P->>C: a change, with its position in the log
    Note over C: waits up to 10 seconds, collects more
    C->>M: store the file
    M-->>C: stored
    C->>P: confirmed up to here
    Note over P: only now may Postgres forget the change
```

If capture crashes after storing and before confirming, Postgres sends the same changes again. We then have them twice, and that is harmless,
because of the second idea. The opposite order would lose changes, and nobody would notice.

### A number for every change, and never a clock

Every change gets a **change number** of 30 digits: 4 for the generation, 16 for the position in the Postgres log, and 10 for the place inside the transaction.
The last change of Alexis W., whom we follow below, has this one:

```text
0000 0000000000355927 0000000001
│    │                └ first change of that transaction
│    └ log position: 355927
└ generation: 0, because this change came before the first resync
```

A log position means something on one server only. So every new full copy (`run.cmd resync`) starts a new **generation**, and what comes after it sorts after everything
before it, also when the HR database has moved to another server. Here that happened once, on 27 December at 03:12, so new changes begin with `0001`. The column `dms_stream_position` holds the first 20 digits: generation and log position.
More in [src/sources/hr/README.md](../src/sources/hr/README.md#the-generation-number).

The number gives the exact order in which the database saved things. A clock can't do that: it can jump back, and two changes can carry the same
millisecond. The same change always has the same number, however often it arrives. (The generated history uses small numbers, 1, 2, 3 and so on. After the
first load the real log stood at `0/DE95D98`. That is Postgres' own notation for 233,397,656. So any real change sorts after the generated ones.)

## One record, from start to end

**Alexis W.** is an employee with four versions, because three things happened after the first copy: a raise, a full-time job, and a new field that was filled in. You can
repeat every query below. Set `export MSYS_NO_PATHCONV=1` first when you use Git Bash.

### 1. In the application

Postgres knows only the last state:

```bash
docker compose exec -T source-db psql -U hr_admin -d hr_app -c "
  SELECT class, state, zip_code, salary, employment_type, marital_status, updated_at
  FROM app.employee WHERE id::text LIKE '8d4c9d5e-%'"
```

```text
   class   | state | zip_code | salary | employment_type | marital_status |         updated_at
-----------+-------+----------+--------+-----------------+----------------+----------------------------
 Full-Time | TX    | 76071    |  22500 | FULL_TIME       | SINGLE         | 2026-11-12 22:42:26.679+00
```

### 2. In the log

The year of history in this project is generated. It came as files, in the form in which capture writes them. So Alexis's changes were never in the log of this database.
Everything that happens in the application from now on is.

An example: somebody changes Alexis back to part-time. The application saves two things in one transaction: the employee, and a line in its own
change log. Capture receives messages of this form (shortened):

```json
{"action": "B", "lsn": "0/...", "timestamp": "..."}
{"action": "U", "table": "employee",            "columns": ["the new row"], "identity": ["the old row"]}
{"action": "I", "table": "employee_change_log", "columns": ["the new row"]}
{"action": "C"}
```

Both changes share the log position. The counter keeps their order: the employee has `...0000000001`, the log line `...0000000002`.

### 3. As a file

Every table has files of its own. Alexis's last change is in `hr/app/employee/2026/11/15/20261115-235959000000.parquet`. That file holds a week of the generated
history: 2,293 events, of which 154 inserts, 2,138 updates and 1 delete.

Live capture doesn't wait a week. It writes a file after ten seconds, if anything changed, and keeps a list of them. Right after the first load this list is empty, because nobody
has changed anything in the application yet. `.\run.cmd activity 300` makes 300 changes.

```bash
docker compose exec -T platform-db psql -U platform_admin -d ops -c "
  SELECT table_name, path, inserts, updates, deletes, written_at FROM ops.capture_batch ORDER BY id"
```

### 4. In bronze

After the first load, bronze had four events for Alexis. They came in four files and two runs:

```bash
docker compose exec -T trino trino --output-format ALIGNED --execute "
  SELECT op, dms_timestamp, dms_change_seq, class, state, zip_code, salary, employment_type, marital_status, _batch_id, _source_file
  FROM lakehouse.bronze.employee WHERE id LIKE '8d4c9d5e-%' ORDER BY dms_change_seq" 2>/dev/null
```

| Op | When (UTC) | Class | Yearly pay | Hours | Marital status | Run | From file |
|---|---|---|---|---|---|---|---|
| I | 2026-01-01 00:00:00 | Part-Time | 11,800 | part | | 1 | `LOAD00000001` |
| U | 2026-03-17 20:00:03 | Part-Time | 12,200 | part | | 1 | `2026/03/22/...` |
| U | 2026-04-14 16:19:29 | Full-Time | 22,500 | full | | 1 | `2026/04/19/...` |
| U | 2026-11-12 22:42:26 | Full-Time | 22,500 | full | SINGLE | 3 | `2026/11/15/...` |

`I` is insert, `U` update, `D` delete. The first file, `LOAD00000001`, is a full copy of the table. The history starts there. The column `marital_status` didn't
exist before September: the application added it, and it travelled through to gold without a code change.

The query shows a fifth event now, from `LOAD00000002`. That is the resync of 27 December, which sent every record again. Nothing in it is new, so silver made no version of it.

### 5. In silver

SCD2 ("slowly changing dimension, type 2") is a long name for a simple idea: **don't overwrite a row, close it and add a new one.** Each version says from when
until when it was true.

```bash
docker compose exec -T trino trino --output-format ALIGNED --execute "
  SELECT _valid_from, _valid_to, _is_active, class, state, zip_code, salary, employment_type, marital_status
  FROM lakehouse.silver.employee WHERE id LIKE '8d4c9d5e-%' ORDER BY _change_seq" 2>/dev/null
```

| Version | `_valid_from` | `_valid_to` | `_is_active` | What is new |
|---|---|---|---|---|
| 1 | 2026-01-01 00:00:00.000 | 2026-03-17 20:00:03.973 | no | part-time, 11,800 a year |
| 2 | 2026-03-17 20:00:03.973 | 2026-04-14 16:19:29.011 | no | a raise, to 12,200 |
| 3 | 2026-04-14 16:19:29.011 | 2026-11-12 22:42:26.679 | no | full-time, 22,500, and so in the class Full-Time |
| 4 | 2026-11-12 22:42:26.679 | 9999-12-31 00:00:00.000 | **yes** | marital status filled in |

Each version ends exactly where the next one starts. The start belongs to the version, the end doesn't, so every moment has exactly one answer. "What was Alexis's class
on 31 March?" is now a simple question:

```sql
SELECT class, employment_type, salary FROM lakehouse.silver.employee
WHERE id LIKE '8d4c9d5e-%'
  AND _valid_from <= TIMESTAMP '2026-03-31 12:00:00 UTC' AND _valid_to > TIMESTAMP '2026-03-31 12:00:00 UTC';
-- Part-Time | PART_TIME | 12200.0
```

### 6. In gold

One row, the active version. It has the same values as Postgres in step 1, and the same change number as version 4.

```bash
docker compose exec -T trino trino --output-format ALIGNED --execute "
  SELECT class, state, zip_code, salary, employment_type, _valid_from, _updated_at
  FROM lakehouse.gold.employee WHERE id LIKE '8d4c9d5e-%'" 2>/dev/null
```

### 7. Checked against the source

This is the way of the table `employee`, with Alexis's last change in it, during the first load on 27 December:

| Time (UTC) | What happened |
|---|---|
| 01:49:49 | 8,155 new events in bronze |
| 01:50:25 | In silver: 8,113 versions added and 6,546 closed, in one commit. One of each is Alexis's |
| 01:51:03 | The eight rules passed for all 24,389 versions of `employee` |
| 01:51:31 | In gold |
| 01:52:11 | `employee` compared with Postgres: 10,000 records, 0 differences |

**How long does a live change take?** Later that day we made 1,272 changes in the application and started the run by hand right away. They were stored as files after 12 seconds, in gold after 1 minute
51 seconds, and in the reports after 4 minutes 15 seconds. Normally a change waits for the hourly run at five minutes past the hour.

Alexis's changes have a consequence. The raise in March counts for nothing by law. The full-time job in April brought a higher allowance, and from May on it was enough. In January 2027 it
no longer is. How that is calculated is in [`dbt-reports.md`](dbt-reports.md). Alexis's five recommended plans are in [`pipeline-recommendations.md`](pipeline-recommendations.md).

## How silver is built

For every record with news, the job takes **all** events of that record from bronze, not only the new ones, and builds the whole timeline again:

1. The same change number twice? Keep one.
2. Sort by change number.
3. Calculate a code (`_row_hash`) over all columns, except `updated_at`. Is it the same as the one before? Then nothing really changed, and there is no new version.
4. A version lasts until the next one starts.

Then it compares the result with the table and writes only the differences, in one commit (`src/utils/merge.py`). Running the job twice writes nothing the second time.

It would be faster to close the last version and add a new one. But that goes wrong when a change arrives late. Rebuilding gives the same result however often, and in whichever
order, files arrive.

In numbers, for `employee`, after the first load:

| | |
|---|---|
| Events in bronze | 24,490 |
| of which arrived twice | 80 |
| Different events | 24,410 |
| Deletes: they end a version, but don't start one | 21 |
| Saves that changed nothing | 0 |
| **Versions in silver** | **24,389** |

The generated history has no saves that changed nothing, not in any table. A real application has them, and a resync sends every record again, also those that didn't change. Step 3 is for those.

## What can go wrong, and what happens then

### A file arrives twice

About 1 in 200 changes of the generated history was sent twice on purpose. After the first load, bronze had 401,054 events in its 28 tables, of which 1,450 were repeats. Bronze keeps both, because
it shows what arrived. Silver drops one:

```bash
docker compose exec -T trino trino --output-format ALIGNED --execute "
  SELECT count(*) AS events, count(DISTINCT dms_change_seq) AS different FROM lakehouse.bronze.employee" 2>/dev/null
```

### A change arrives late

The plan of one enrollment (`benefit`, id `00f4b29e-...`) was put in the cart on 11 November. That first event came in the file of **22 November**. The three changes after it
were already in the file of 15 November. Silver has them in the right order anyway:

| Version | From | Status | Arrived in file |
|---|---|---|---|
| 1 | 11 Nov, 16:39 | IN_CART | 22 November |
| 2 | 11 Nov, 16:50 | READY_TO_APPLY | 15 November |
| 3 | 12 Nov, 17:43 | CARRIER_APPLICATION_SENT | 15 November |
| 4 | 13 Nov, 10:43 | AWAITING_PAYMENT | 15 November |
| 5 | 17 Nov, 22:05 | ENROLLMENT_CONFIRMED | 22 November |

### A record is deleted

Frederick Y. (id `9b86af7d-...`) was entered on 23 February and deleted the next day. Silver keeps the version. It ends at the moment of the delete and has `_is_deleted = true`. Gold has no
row, like the application. If a deleted record comes back later, it gets a new version, and the gap between the two is allowed. A gap without a delete breaks one of the eight rules.

Sometimes the application changes the key of a row, for example the number of a chosen doctor. For us another key is another record: the old one ends with a delete, and a new one
starts.

### A value or a column that doesn't fit

| What the application does | What the pipeline does |
|---|---|
| Adds a column | It travels through to gold by itself. The daily check `known_columns` reports it, until somebody has [looked at it](../src/sources/hr/README.md#a-column-that-nobody-has-looked-at-yet). Until then, whatever looks like a social security or tax number in it is stored as a code |
| Adds a column **with a default value** | Postgres doesn't write the filled-in value to its log for rows that already exist. For those the column stays empty in gold, and the daily comparison reports them. `run.cmd resync` brings the values |
| Gives a column another name | For us that is a new column. The old one stays, and becomes empty for every record that changes. The daily comparison fails until it is repaired: [runbook](runbook.md#a-column-in-the-hr-database-changed) |
| Removes a column | Our tables keep it. A record has its last value in gold until its next change, and is empty after that. The older versions in silver keep theirs. The daily check `known_columns` reports it |
| Makes a number column wider (`integer` to `bigint`) | Our tables are made wider too |
| Gives a column another type, and something could get lost | Bronze refuses the file. The run stops there, so silver and gold wait for all tables, until a person decides. The steps are in the [README](../src/sources/hr/README.md#a-column-gets-another-type) |
| Saves a moment (`timestamp`) that no file can hold, such as `infinity` | That one value becomes empty and is reported as refused. Everything else goes on. A `date` column travels as text, so it keeps such a value |

### Something crashes

| Where | What the next start does |
|---|---|
| Capture, before the file is stored | Postgres sends the changes again |
| Capture, after storing and before confirming | The changes arrive in a second file, with the same numbers. Silver drops them |
| Bronze, after the commit and before it noted which files are done | It looks in the table itself for the file name, and skips the file |
| Silver or gold, at any point | A commit is all or nothing. The job starts again from the last run it finished, and writes only what is missing |
| A resync, before all tables were copied | Capture doesn't start, because its new bookmark has no complete copy yet. Run the resync again |

### Capture was away too long

If capture is down until 5 GB of log have piled up, Postgres throws the oldest part away. Capture then refuses to continue, because it would skip changes without telling anybody.
Alerts come long before that: about 8 minutes after the last sign of life, and at 500 MB. If somebody removes the bookmark itself, capture waits and gives no sign of life, so the same
alert comes. The repair is always a **resync**:

```powershell
.\run.cmd resync
```

It makes a new bookmark and copies all tables exactly as they were at that moment (the first time as `LOAD00000002.parquet`). For records that have disappeared, bronze adds a delete. Records that
didn't change get no new version. On 27 December all 262,715 records were copied in 12 seconds, and not one row in silver or gold changed, because nothing had been lost. The end result is right again, but what happened in between is lost: a record that changed twice while nobody was reading gets one new version instead of two,
and that version starts at the time of the resync.

A `TRUNCATE` in the application's database isn't captured either. It is reported as refused, and the next daily comparison fails. A resync repairs this too, also when the table is
still empty: every table gets a `LOAD` file, and an empty one tells bronze that all its records are gone.

### Everything runs, and the result is wrong

That is why two checks don't trust the pipeline. A third one reads the whole history again.

- **Gold against Postgres** (`source_vs_gold`). The comparison reads Postgres as plain text and converts it by a different route than the pipeline, so both can't make the same
  mistake. Changes that are still waiting in files are recognised and not counted as wrong. After the first load: 28 tables, 262,591 records, 0 differences. After live changes and a resync: 262,715 records, again 0.
  One column is left out: `updated_at`. A save that changes nothing else makes no new version, so gold keeps the older time. The result names the columns that were compared
  and the ones that were left out.
- **Our history against the application's own change log** (`history_vs_app_log`). The application writes its own log when an address, a class or a kind of job changes. For 3,698 of those
  entries we looked up our version at that moment. All of them agreed. One of them is Alexis's full-time job in April, and one is Theresa's move in March.
- **The eight rules, for every table** (`scd2_valid`). The hourly run checks only tables with new versions. Once a day all of them are checked, also those that nobody touched.

```bash
docker compose exec -T platform-db psql -U platform_admin -d ops -c "
  SELECT check_name, table_name, passed, checked_count, failed_count, skipped_count, checked_at
  FROM ops.data_check WHERE check_name IN ('source_vs_gold', 'history_vs_app_log') ORDER BY id DESC LIMIT 29"
```

## Personal data

| What | Where it is readable | What we do |
|---|---|---|
| Social security number (`ssn` in `employee`, `dependent` and `insured`) | Only in the application's database | Capture replaces it with a keyed code (HMAC-SHA256) while the change is still in its memory. The number never reaches a file |
| Tax number of an employer (`tax_id`) | Only in the application's database | The same. The owner of a small company may use their own social security number for it |
| The same numbers in a new column that nobody has looked at yet | Usually only in the application's database | Capture goes by the name of the column, and in text by the form of each value ([the rules](../src/sources/hr/README.md#a-column-that-nobody-has-looked-at-yet)). **The gap:** a number in a column of numbers with a name that says nothing is stored readable, and so is one in an unusual form. The daily check only reports the column |
| Name, birth date, address, email, phone, pay | Application, landing files, bronze, silver and gold | Kept, because the pipelines need them (age and address decide the price of a plan). The reports shorten names and email addresses |

The code is always the same for the same number, so it still tells whether two records belong to the same person. A text without any digit, such as "applied for", gets no code: otherwise
everybody who wrote that would look like one person. A plain hash wouldn't be safe: there are only a billion possible numbers, so anybody could
try them all. The secret key prevents that. The key is the setting `PII_HASH_KEY`. **Never change it on a running system**: every code would be different afterwards, and the comparison with
Postgres would report every person.

Trino has no login on this laptop. Before real data goes in, it needs one. See the known limits in [`decisions.md`](decisions.md).

## How to run it

```powershell
.\run.cmd activity 300            # 300 realistic changes in the HR application
.\run.cmd run dag_hr_history      # bring them to gold now. One to two minutes
.\run.cmd run dag_data_quality    # the same, and then compare everything with Postgres
```

What did the last run do?

```bash
docker compose exec -T platform-db psql -U platform_admin -d ops -c "
  SELECT layer, table_name, status, rows_read, rows_inserted, rows_updated, rows_deleted
  FROM ops.job_run WHERE pipeline = 'hr_history' AND status <> 'skipped' ORDER BY id DESC LIMIT 20"
```

Silver usually writes more rows than bronze received, because each new version also closes the one before.

### Running it again

- **The same run again:** just start it. Without new changes, every table is `skipped`.
- **One table looks wrong:** build it again from bronze. First silver, then gold, then the comparison:

  ```bash
  docker compose --profile jobs run --rm --no-deps spark-job src/sources/hr/job_silver_hr_scd2.py --rebuild employee
  docker compose --profile jobs run --rm --no-deps spark-job src/sources/hr/job_gold_hr.py --rebuild employee
  ```

  A rebuild compares every column of every record, and writes only what differs. Bronze is never changed. So everything after it can always be built again.
  Then prove it with `.\run.cmd run dag_data_quality`. It checks the eight rules for every table and compares gold with Postgres.
- **Find the cause first.** The skill `reconcile-mismatch` follows one record through the layers, as this document did.
- **Everything from zero:** `.\run.cmd reset` deletes all data (it asks first). Then `.\run.cmd up` and `.\run.cmd load-history`. That replays a year of history. On 27 December it took 23 minutes. It
  works once: when the history is already there, a second `load-history` is refused.
