# Pipeline 1: every change in the HR application, kept forever

The HR application stores only how things are now. If somebody moves, the old address is gone. This pipeline reads every
change from the database's own log, and keeps the full history next to the current state.

```text
Postgres write-ahead log
   │  capture/service.py         always running; one file per table every 10 seconds, if anything changed
   ▼
s3://landing/hr/app/<table>/     LOAD00000001.parquet, then 2026/12/26/<time>.parquet
   │  job_bronze_hr.py           adds new files to bronze.<table>; never changes or removes a row
   ▼
bronze.<table>                   every event, exactly as it arrived
   │  job_silver_hr_scd2.py      events become versions with a start and an end (SCD2)
   ▼
silver.<table>                   every version of every record
   │  job_check_scd2.py          eight rules; a broken history stops the run here
   │  job_gold_hr.py             the active version of every record that still exists
   ▼
gold.<table>                     equal to Postgres, with two exceptions
```

The exceptions: personal numbers are codes, and `updated_at` is the time of the last save that really changed something.
The daily comparison (`src/quality/job_compare_source.py`) leaves `updated_at` out, and says so in its result.

`dag_hr_history` runs the four jobs every hour. A quiet hour costs about a minute and writes nothing.

## Files

| File | What it does |
|---|---|
| `tables.py` | The 28 tables, their keys, and which columns hold personal numbers. The only place that lists tables |
| `ddl/schema.sql` | The application's database, as it creates it itself. Also the list of columns that somebody has looked at |
| `personal.py` | Which values are personal numbers. Whoever writes or compares asks here |
| `capture/service.py` | Reads the log, writes files, then confirms. In that order, so a crash repeats changes but loses none |
| `capture/files.py` | The file layout, modelled on AWS DMS ([not the same](../../../docs/aws-and-vm.md#aws-dms-instead-of-our-capture-service)). Live capture, the history loader and a resync all use it |
| `capture/server.py` | Remembers which database server the changes come from, and in which [generation](#the-generation-number) we are |
| `capture/resync.py` | A new full copy, for when changes were lost: the log was thrown away, a table was emptied with `TRUNCATE`, or the database moved |
| `load_history.py` | Turns the workbook into a year of change files, and fills Postgres with the end result |
| `job_*.py` | The three layers. Each explains itself at the top |

## The rules of the history

1. **Order comes from the change number, not from the clock.** Clocks jump back; the log of a server doesn't. `_change_seq`
   is the [generation](#the-generation-number) (4 digits), the log position (16 digits) and a counter (10 digits).
2. **The same change may arrive twice.** It has the same change number both times, and one is dropped.
3. **A change may arrive late.** Every record with news is built again from all its events, so it lands in the right place.
4. **An event that changes nothing makes no version.** `_row_hash` covers all business columns; `updated_at` is not one.
5. **A deleted record keeps its versions.** The last one ends at the moment of deletion and has `_is_deleted = true`.
6. **A new column needs no code change.** It travels with the files. Existing versions stay as they are, because empty
   columns are left out of the hash. One exception: see "a new column with a default value" below.
7. **Another key is another record.** When the application changes a key (the number of a chosen doctor), the old record
   ends with a delete and a new one starts.

| Column | Meaning |
|---|---|
| `_valid_from`, `_valid_to` | From (inclusive) and until (exclusive) when this version was true. Open end: `9999-12-31` |
| `_is_active` | This is the current version, and the record still exists |
| `_is_deleted` | The record was deleted at the end of this version |
| `_change_seq` | The change that started this version |

**How it looked on a day:**

```sql
SELECT * FROM lakehouse.silver.employee
WHERE id = '...' AND TIMESTAMP '2026-05-31 12:00:00 UTC' >= _valid_from AND TIMESTAMP '2026-05-31 12:00:00 UTC' < _valid_to;
```

## The generation number

A log position only means something on the server that gave it. After a restore or a move, the HR database counts from a lower
position again. Its changes would sort before everything we already have, and the old values would win for ever, without any
error. So the change number starts with a generation:

```text
0001 0000000028216400 0000000001
│    │                └ counter within the transaction
│    └ position in the log of the server
└ generation: how often a full copy started again
```

- **It goes up with every resync**, also on the same server. Then nobody has to find out first what happened to the database.
- **It stays the same** after a restart, a power cut or a day without capture.
- **It is 0 until the first resync.** The number is then simply the log position, so data from before generations existed stays valid.

The platform keeps it in the run log: `ops.platform_state`, name `captured_server`, together with the number and the timeline of the
server. Capture compares them each time it starts. On another server it reads nothing and stops with an error.

### After a restore or a move of the HR database

**Always run a resync, also when capture doesn't complain.** It notices another server, a standby that took over, and a log that
ends before the place where we were. It can't notice a disk that was put back if the log has grown past that place again
before capture looked.

1. If you can plan it: stop the application, wait until capture has read everything (System in Grafana, "Changes the HR system
   keeps for us"), then `docker compose stop capture`. What capture hasn't read by then is lost; only its end result comes back.
2. Restore or move the database. A new server needs `wal_level=logical`, the plugin `wal2json`, and the logins `capture`
   and `publisher` with the passwords we already use (`docker/source-db/20-capture-role.sh`).
3. Another address? Change `SOURCE_DB_HOST` at the top of `docker-compose.yml`, then `run.cmd up`. Capture doesn't read
   anything yet: that is right.
4. `run.cmd resync`. Now the application may start again.
5. `run.cmd run dag_data_quality` compares every record with the HR database.

After a restore, records that were made since the backup are gone from the application. They get a delete at the moment of the
resync, and values that went back get a new version. The history keeps what we had seen.

`run.cmd restore`, which puts the whole platform back from a backup, runs the resync itself.

## Personal numbers

Social security numbers (`ssn`) and the tax numbers of employers (`tax_id`) are replaced by a keyed code (HMAC-SHA256)
while capture still holds them in memory, so they never reach storage. The tax number is on the list because the owner of a
small company may use their own social security number for it. The same number always gives the same code, so records can
still be matched. A text without digits, such as "applied for", gets no code: otherwise strangers would look like one
person. The social security numbers in this project start with 666, which is never issued to anybody.

### A column that nobody has looked at yet

The two names are in `PII_COLUMNS` (`tables.py`). The application can add a column without telling us, so one that isn't in
`ddl/schema.sql` is treated with care (`personal.py`):

- A name like `spouse_ssn`, `itin` or `social_security_no`: every value with a digit in it becomes a code.
- Any other name: each text with something in it that looks like such a number becomes a code as a whole: `666-12-3456`, also with
  dots, spaces or slashes, `98-7654321`, or nine digits in a row, wherever they stand. ZIP codes, phone numbers, dates and IDs
  stay as they are. An order number of nine digits becomes a code, too.
- **What this can't see:** a number in a column of numbers with a name that says nothing, such as `reference bigint`. Nine
  digits can just as well be an amount there. Nor a number that somebody wrote in an unusual form, such as `6661 23456`.

The daily comparison reports the column as the check `known_columns`, until somebody has decided:

1. Is it personal? Then add its name to `PII_COLUMNS`. Has the column been stored already? Then first run `docker compose stop capture`
   and ask the owner: what was readable stays readable, in the files of the landing zone and in bronze, silver and gold. Was it a
   column of numbers? Its codes are text, and bronze refuses the file until the old column has another name:
   [A column gets another type](#a-column-gets-another-type).
2. Add it to its table in `ddl/schema.sql`, and start the platform with the new images: `run.cmd up`. From then on its values are
   no longer judged.
3. Is it not personal, but the check says that something in it was `coded`? Then `run.cmd resync` brings the real values. If its
   name was the reason, first make an exception for that name in `NAMED_SO` (`personal.py`): a name like `spouse_tin` always means codes.

A column that the application has removed is reported by the same check. Take it out of `ddl/schema.sql`.

## When something goes wrong

| What happens | What the pipeline does | What you do |
|---|---|---|
| Capture stops | Postgres keeps the log. An alert comes about 8 minutes after the last sign of life | Start it. It continues where it stopped |
| Capture is away so long that Postgres drops the log (5 GB) | Capture refuses to continue. An alert fires | `run.cmd resync` |
| The bookmark (replication slot) in Postgres is gone | Capture waits and gives no sign of life, so the alert fires | `run.cmd resync` |
| A resync stops halfway | Its bookmark is removed, and capture doesn't start | `run.cmd resync` again |
| Somebody starts a second resync at the same moment | It is refused, and the first one goes on | Nothing |
| The HR database was restored, moved, or a standby took over | Capture refuses to read on. An alert fires | [See above](#after-a-restore-or-a-move-of-the-hr-database) |
| A file with an unknown name lies in `hr/app/`, such as `LOAD0000000A.parquet` | Bronze stops before it loads anything, and names the file | Find out who put it there, and move it out of `hr/app/` |
| A job stops halfway | The commit is all or nothing. The next run does the rest | Nothing |
| A table looks wrong | | `job_silver_hr_scd2.py --rebuild <table>`, then the same with `job_gold_hr.py` |
| Somebody uses `TRUNCATE` in the application's database | Reported as refused. The daily comparison fails | `run.cmd resync`. It also works for a table that is still empty |
| A value fits in no file, such as `infinity` as a moment (`timestamp`) | It becomes empty and is reported as refused. Everything else goes on. The daily comparison keeps naming the record | Correct the value in the application |
| `NaN` or `Infinity` in a number column | It becomes empty. Postgres's change log already leaves it out, so capture can't report it; a resync does. The daily comparison names the record either way | Correct the value in the application |
| The application adds a column | It flows to gold. The check `known_columns` reports it, and a personal number in it is stored as a code | [The steps above](#a-column-that-nobody-has-looked-at-yet) |
| The application adds a column with a default value | Postgres doesn't log the value for rows that already exist, so it stays empty for them. The daily comparison fails | `run.cmd resync` |
| The application gives a column another name | It arrives as a new column. The old one stays, and becomes empty for every record that changes. The daily comparison fails | `docs/runbook.md`, "A column in the HR database changed", and [the steps above](#a-column-that-nobody-has-looked-at-yet) |
| The application removes a column | The tables keep it. It becomes empty for every record that changes. The check `known_columns` reports it | Take it out of `ddl/schema.sql`. If something reads the column: the same section of the runbook |
| A number column gets wider (`integer` to `bigint`, more digits before the decimal point) | The tables are widened too | Nothing |
| A column gets another type in which something would get lost | Bronze refuses the file and the run stops. Nothing is rounded | See below |

### What a resync does and doesn't do

It makes a new bookmark and copies every table as it was at that moment. A record that isn't in the copy gets a delete,
also when its insert was still waiting in a file. All those changes carry the time of the resync: what really happened in
between, and when, is lost. The application can go on during a resync: its changes come after the copy.

It reads 5,000 rows at a time, so a large table needs no more memory than a small one.

### How large it may become

Every run lists all files in `hr/app/` to find the new ones. There are about 1,000 after the first load; 20,000 files took
3 to 7 seconds. So with 500,000 files, the listing alone would take one to three minutes of every hourly run. Then let it
start after the newest loaded file of each table, and keep one complete listing a day: a clock that jumps back can give a
new file an older name.

For one changed record, silver reads the complete bronze table, and the check reads the complete silver table. That stays cheap
for long: the largest table (`benefit`) has 86,000 events today (every resync adds all its records once more), and with 6.6 million (1.5 GB) it took 6 seconds in silver and 3 in the
check. This was measured on a local disk with 12 columns. Object storage and wider tables take longer.

### A column gets another type

The message says for example: `premium comes as decimal(12,4), but the table has decimal(12,2)`. Keep the old values under
another name, in `run.cmd sql`, for each of the three layers:

```sql
ALTER TABLE lakehouse.bronze.benefit RENAME COLUMN premium TO premium_until_2026;
ALTER TABLE lakehouse.silver.benefit RENAME COLUMN premium TO premium_until_2026;
ALTER TABLE lakehouse.gold.benefit   RENAME COLUMN premium TO premium_until_2026;
```

Then `run.cmd resync`. The column comes back with its new type, and every record gets a new version from that moment.
Reports about the time before have to read the old column as well.

### A new table

1. Add it to `PRIMARY_KEYS` in `tables.py`, parents before children.
2. Build the images again and start the platform: `docker compose --profile jobs build`, then `run.cmd up`.
3. `run.cmd resync`. It also sets `REPLICA IDENTITY FULL` on the table, without which the log has no complete old rows. If
   you forget this step, capture reports the table as refused when it starts.

The whole story, with one record followed from start to end: `docs/pipeline-history.md`.
