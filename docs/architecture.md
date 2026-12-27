# Architecture

How the parts fit together, what starts what, and what happens when something breaks. Why it was built this way is in [decisions.md](decisions.md); a
number in brackets, such as (decision 7), points to an entry there.

Sizes and times in this document were measured on 27 December 2026, on a laptop where Docker has 18 processor cores and 15.35 GB of memory. What the project can't do is in one
place: [Limits](../README.md#limits) in the README.

## 1. The layers

```mermaid
flowchart LR
    subgraph SRC ["Sources"]
        APP[("hr_app.app<br/>28 tables")]
        FILES["Vendor files<br/>9 CSV files per state and year"]
    end
    subgraph LAKE ["MinIO"]
        LAND["landing<br/>files as they came"]
        BR["bronze"]
        SI["silver"]
        GO["gold"]
        RE["reports"]
    end
    SERV[("hr_app.serving<br/>recommendations")]
    OPS[("ops<br/>run log")]
    APP -- capture --> LAND
    FILES --> LAND
    LAND -- Spark --> BR -- Spark --> SI -- Spark --> GO -- "dbt on Trino" --> RE
    SI -- "history for the reports" --> RE
    GO -- Spark --> SERV
    RE -- "totals only" --> OPS
```

| Layer | Where | Rule | Tables |
|---|---|---|---|
| Landing | bucket `landing` | Files as they came. Never changed, never deleted | |
| Bronze | `lakehouse.bronze` | Everything that ever arrived, plus where and when. Everything after it can be built again from here | 28 HR, 9 vendor |
| Silver | `lakehouse.silver` | Real types. HR tables keep every version of every record, with the time it was true (called SCD2) | 28 HR, 3 plans |
| Gold | `lakehouse.gold` | One row per thing, ready to use. Written only after a check: the history has no gaps, no plans went missing | 28 HR, 3 plans, expected cost, recommendations |
| Reports | `lakehouse.reports` | Written by dbt. The reports are built from silver and gold, never from bronze. dbt works in `reports_build`, and only what passed all tests is copied to `reports`. What the plans looked like earlier is in `reports_history` | 2 reports, and the totals for the dashboards |
| Serving | Postgres, `hr_app.serving` | What the application reads back | 1 |

Every job writes what it did to the run log (`ops.job_run`): rows read, added, changed, removed and refused, or the error, and which version of our code it was (`code_version`, decision 5). Grafana, dbt and people all read that log (decision 22).

## 2. Services and networks

```mermaid
flowchart TB
    subgraph NET ["Docker network benefits-lakehouse"]
        SDB[("source-db<br/>Postgres 16")]
        PDB[("platform-db<br/>Postgres 16")]
        CAP["capture"]
        MIN["minio<br/>file storage"]
        CAT["catalog<br/>list of tables"]
        TRI["trino<br/>query engine"]
        AIR["airflow-api, airflow-scheduler,<br/>airflow-dag-processor"]
        PROXY["docker-proxy<br/>in a network of its own"]
        JOB["one container per job<br/>Spark 5 GB or dbt 768 MB"]
        PROM["prometheus and 4 exporters"]
        GRA["grafana"]
        MAIL["mail<br/>local mailbox"]
    end
    SOCK{{"Docker on the laptop"}}

    SDB --> CAP --> MIN
    AIR --> PROXY --> SOCK -- "starts and removes" --> JOB
    JOB --> MIN
    JOB --> CAT --> PDB
    JOB --> PDB
    JOB --> SDB
    TRI --> CAT
    TRI --> MIN
    TRI -- "run log, read only" --> PDB
    GRA --> PDB
    GRA --> PROM
    GRA --> MAIL
```

| Service | Does | Open on this computer | Memory limit |
|---|---|---|---|
| `source-db` | The HR application's database. Not ours in real life, so it is a server of its own | 5433 | 512 MB |
| `platform-db` | Three databases: Airflow, the list of tables, the run log | 5434 | 512 MB |
| `minio` | File storage that speaks the same language as Amazon S3 (decision 27) | 9000, 9001 | 768 MB |
| `catalog` | Knows which files belong to which version of which table. Spark and Trino both ask it. Its image is made for tests (decision 27a) | | 512 MB |
| `trino` | Answers SQL questions: dbt, checks, people | 8085 | 3328 MB |
| `capture` | Reads the change log of `source-db` and stores files. Always runs | | 256 MB |
| `docker-proxy` | Lets the scheduler of Airflow start containers, and hides the rest of Docker (decision 4) | | 64 MB |
| `airflow-api` | The Airflow screen, and what running tasks talk to. Its login is made for development (decision 27a) | 8080 | 768 MB |
| `airflow-scheduler` | Decides what runs, and starts it | | 1280 MB |
| `airflow-dag-processor` | Reads the DAG files | | 512 MB |
| `statsd-exporter`, `postgres-exporter`, `source-db-exporter` | Turn numbers of Airflow and the databases into measurements | | 64 MB each |
| `blackbox-exporter` | Opens the addresses of `catalog` and `airflow-api`, and says whether they answer. Those two don't measure themselves | | 64 MB |
| `prometheus` | Keeps measurements for 30 days or 2 GB, whichever comes first | 9090 | 384 MB |
| `grafana` | Dashboards and alerts | 3000 | 512 MB |
| `mail` | A mailbox for alerts. Nothing leaves the laptop (decision 24) | 8025 | 64 MB |

`airflow-init` runs at each start, sets up Airflow's database, the admin password and the pool, and stops.

**Two networks.** All services and jobs share one, and find each other by name. The second holds only `docker-proxy` and `airflow-scheduler`, so no other container can
reach the proxy. Containers for tests have no network at all (`dev`, `dag-tests`), or a separate platform with its own network, volumes and no open ports
(`benefits-lakehouse-test`).

## 3. Databases and logins

Every service has a login of its own that can do only its own work. The passwords are random and made at the first start.

| Server | Database, schema | Holds |
|---|---|---|
| `source-db` | `hr_app`, schema `app` | The 28 tables of the application |
| | `hr_app`, schema `serving` | `plan_recommendations`, written by us, read by the application |
| `platform-db` | `airflow` | Airflow's own administration |
| | `iceberg_catalog` | Which files belong to which table |
| | `ops` | Run log, how far each job has read, loaded files, refused rows, checks, state of capture, dbt results, names and figures for the dashboards |

| Login | On | May |
|---|---|---|
| `hr_admin` | source | Everything. It plays the application: test data, `run.cmd activity`. A resync uses it to switch on complete old rows for a new table |
| `capture` | source | Read the change log and the tables. Write nothing |
| `publisher` | source | Read and write `serving`, nothing else |
| `monitor` | source | See statistics, no table |
| `platform_admin` | platform | Everything. Only for people |
| `airflow`, `catalog`, `ops` | platform | Its own database. Jobs write the run log as `ops` |
| `reader` | platform | Read `ops`, see statistics. Used by Grafana, Trino and the exporter |

`source-db` has settings that capture needs: `wal_level=logical` (the log describes rows, not only disk blocks), `REPLICA IDENTITY FULL` on every table (an update also carries
the old row), and `max_slot_wal_keep_size=5GB` (it keeps at most 5 GB of changes that nobody has read).

## 4. What starts what

A DAG is a chain of steps in Airflow. All times are UTC. Recommendations, reports and dashboards count days as the employers do, in US Central time: a deadline "until 15 December" ends
at midnight there.

```mermaid
flowchart LR
    CLOCK1(["every hour at :05"]) --> HR["dag_hr_history<br/>HR data"]
    CLOCK2(["every night 02:30"]) --> PF["dag_plan_feed<br/>Health plans and prices"]
    CLOCK3(["every day 05:40"]) --> DQ["dag_data_quality<br/>Accuracy check"]
    CLOCK4(["Sunday 03:15"]) --> MT["dag_iceberg_maintenance<br/>Weekly clean-up"]
    HAND(["run.cmd load-history, once"]) --> LH["dag_load_history<br/>First load"]
    CLOCK5(["every day 06:15"]) --> REC
    CLOCK6(["every day 06:45"]) --> DBT
    HR -- "HR_GOLD, if anything changed" --> REC["dag_recommendations<br/>Plan recommendations"]
    PF -- "PLAN_GOLD, if anything changed" --> REC
    REC -- "RECOMMENDATIONS, always" --> DBT["dag_dbt_reports<br/>Reports"]
    LH -- RECOMMENDATIONS --> DBT
    DQ -- "starts it first and waits" --> HR
```

HR_GOLD, PLAN_GOLD and RECOMMENDATIONS are Airflow *assets*: names for data that changed. A DAG can wait for an asset instead of a time. The recommendations do both: they follow every
change, and they run once a day just after midnight where the employers are, because time passes without any change in the data. Windows close then, and lists have to freeze. The
reports follow them, and have a time of their own as well, half an hour later: if the recommendations failed, they announce nothing, and "covered today" still has to be about today.

| DAG | Steps, in order | Took | Stops itself after |
|---|---|---|---|
| `dag_hr_history` | bronze, silver, check of the history, gold, announce | 56 to 75 s without changes, 108 s with 1,272 changes | 55 minutes |
| `dag_plan_feed` | bronze (looks at the whole delivery first), three silver tables, check of the number of plans, expected cost, plan catalogue, announce | 127 s without a new delivery. 3 to 3.5 minutes per delivery, inside the first load. 4 minutes when everything is built again from bronze | 2 hours |
| `dag_recommendations` | ranking, publish, announce | 60 to 74 s | 1 hour |
| `dag_dbt_reports` | was the last check of the history good?, is the input fresh?, build, test and publish | 78 to 99 s | 1 hour |
| `dag_data_quality` | update HR data, compare every record with the HR database, check the whole history of every table | 172 s, HR update included | 2 hours |
| `dag_iceberg_maintenance` | care for every table, shorten the run log | 70 and 73 s for 112 tables | 3 hours |
| `dag_load_history` | the steps above in the order in which it happened: three vendor deliveries, three pieces of HR history, lists for four moments, and one comparison: 44 steps | 21 minutes | 3 hours |

The order inside the pipelines is written down once, in `src/dags/helpers/order.py`. The scheduled DAGs follow it. So does the first load, whose parts stand there as `FIRST_LOAD`, and the
integration tests play the same list on an empty platform. In both pipelines **the check stands before gold**: whatever is wrong with the input, people keep the last good data. The recommendations read only gold. So while a bad vendor delivery waits for somebody, changes in
the HR data are still ranked, with the last good plans and prices.

Rules that hold for all of them:

- **One container per job** (decision 3). It gets its settings as private environment, which Airflow doesn't show. It is removed when it is done.
- **One heavy job at a time** (decision 26). Every Spark and dbt task needs the only slot of the pool `spark`. Waiting is normal, and isn't a hang.
- **One run per DAG at a time.** After a pause, only the newest missed run is made up for. That is enough, because every job continues where the last one stopped.
- **Two more tries** after one minute and longer. Checks aren't tried again: that would only hide a problem. Neither is a job that **refuses** the data, for example a vendor delivery, a list that lost too many people, or a plan year without assumptions.
  The same data would be refused again, and the message would only come later. Such a job ends with the number 65 (`src/utils/refusal.py`).
- **45 minutes for a job**, and two and a half hours for the weekly clean-up. Then Airflow stops it.
- **Until the first load has finished**, the other DAGs stop at their first step, "Is the first load finished?".
- **Nothing new, nothing announced.** A job ends with a line such as `{"changed": 12}`. The last step of a DAG announces its data if a job changed something, or if the run log says that gold has news
  nobody was told about yet. So a step that fails after it changed gold, and then succeeds without changing anything, doesn't swallow the news. The first load tells nobody. So the first
  hourly update after it, and the first nightly look at the vendor's files, announce everything once, although nothing changed. The recommendations and the reports then run for nothing.

A quiet hour still starts four containers for HR data, one after the other, and a quiet night seven for the vendor files. Each finds nothing to do and says so. For the HR data that takes about a minute, for the vendor files two.

## 5. From a change to a dashboard

```mermaid
sequenceDiagram
    participant A as HR application
    participant P as Postgres change log
    participant C as Capture
    participant M as MinIO, landing
    participant J as Jobs, hourly
    participant G as Gold and reports
    A->>P: commit
    P->>C: the change, in commit order
    Note over C: replaces personal numbers with a code<br/>collects for 10 seconds, or 10,000 changes
    C->>M: one Parquet file per table
    C->>P: confirm: you may forget it now
    J->>M: which files are new?
    J->>G: bronze, silver, check, gold
    Note over G: recommendations and reports follow by themselves
```

Measured on 27 December with 1,272 changes in the application, and the DAG started by hand right away: the files were there 12 seconds after the changes, everything was in gold after 1 minute 51 seconds, and
the reports were ready after 4 minutes 15 seconds. In normal use, add the wait for the next hour. A second run found nothing to do and changed no row.

Storing comes before confirming (decision 8). Order comes from the position in the log, not from a clock (decision 9). The four rules of the history itself are in
[pipeline-history.md](pipeline-history.md).

## 6. How the files and tables are laid out

```text
landing/hr/app/<table>/LOAD00000001.parquet                 a full copy: the first load, or a resync
landing/hr/app/<table>/2026/12/26/20261226-184230….parquet  changes. The layout is modelled on AWS DMS, with differences
landing/plan_feed/<delivered>/<year>/<state>/<file>.csv     the vendor's files
lakehouse/warehouse/<layer>/<table>/                        Iceberg: data, and metadata with every version
```

| Tables | Partitions | Written how | Why |
|---|---|---|---|
| bronze HR | none | append only | Small, and always read by key and batch |
| silver and gold HR, plans, benefits, recommendations | none | `sync()`: one MERGE with only the rows that really differ | The largest has under 100,000 rows. Partitions would only make small files |
| `silver.plan_pricing_detailed`, `gold.plan_pricing_zip`, `gold.expected_oop` | plan year, state | `replace_partitions()`: whole partitions, in one commit | They are always rebuilt per state and year. A search for one address reads one partition, sorted by ZIP code, county, age and plan |
| reports | none | built in `reports_build`, tested, then each table is replaced in `reports` in one step | Small, and cheap to build again |

Table sizes after the first load: `gold.plan_pricing_zip` 6,581,454 rows in 16 MB, `silver.employee` 24,389 versions in 5 MB, `gold.plan_recommendations` 84,250 rows in 4 MB.

**Copy-on-write or merge-on-read?** When a row in a file changes, Iceberg can write the file again (*copy-on-write*), or write a small file that says which rows are no longer valid
(*merge-on-read*). Spark uses copy-on-write here, which is its default and is not set anywhere. Writing costs a little more, reading costs nothing extra, and these tables are read much more
often than written. In the last part of the first load, `silver.employee` was written again with all its 16,276 versions, to add 8,113. For a table this small that doesn't matter; for one of many GB, look at it again. Trino does it the other way: the
dbt history of plans (`snp_medical_plans`) has such a small file.

**Format.** Iceberg version 2, Parquet with zstd compression. Version 2 is pinned because Athena can't read version 3 yet, and a table can't go back.

**Versions (snapshots).** Every write makes a new version of the table. `SELECT ... FOR TIMESTAMP AS OF` reads an old one. Don't confuse this with the history in silver: a snapshot says how the *table* looked,
`_valid_from` and `_valid_to` say what was *true*.

**Weekly care** (`job_iceberg_maintenance.py`, decision 1):

| What | Rule |
|---|---|
| Merge small files | when a table has five or more small ones, or files with removed rows. Goal: 128 MB |
| Forget old versions | older than 14 days, but always keep the last five |
| Remove lost files | that no version knows, and that are older than 3 days |
| Shorten the run log | runs and checks 180 days, dbt results and capture files 90 days, refused rows a year |

It visits all six schemas: bronze, silver, gold, and the three of dbt. Not cleaned by anything: the landing files and the list of loaded files (`ops.loaded_file`), both on purpose, because a file that
isn't on the list would be loaded again. And Airflow's own logs and list of runs.

## 7. Memory

| | Limit | In use between jobs |
|---|---|---|
| Services that always run | 9.5 GB together | about 5 GB |
| of which Trino | 3.25 GB | 2.6 GB, and up to 2.9 GB when it is busy. 1.8 GB of that is for Java objects |
| One Spark job | 5 GB: 3 GB for Java, 0.5 GB for buffers, the rest for Python and the system | nothing |
| One dbt job | 768 MB | nothing |

The worst case is 14.5 GB: everything at its limit, plus one Spark job. That is why the pool has one slot. In daily use 12 GB is enough, and `run.cmd up` warns you when Docker has less. Leave it at one slot, also with more memory: the jobs rely on it (decision 26).

Spark works on 4 cores and splits its work into 16 parts. A Trino question may use 1 GB. Tests need memory of their own (4 GB for `dev`), so don't run them while the first load is running.

## 8. Security

| Subject | How | What it doesn't do |
|---|---|---|
| Passwords | Random, made by `run.cmd up`, only in `.env`. Git ignores the file. If the file is missing while the databases still exist, `up` refuses to make new ones. The steps to change one are in the [runbook](runbook.md#change-a-password) | They are plain text on the disk. Keep this file local and use synthetic data only. |
| Settings of jobs | Private environment: Airflow neither shows nor stores them. A job gets only the passwords it needs. Every Spark job: storage and run log. The daily comparison also: the login of capture and the key for the codes. Publishing also: the login of `publisher`. dbt: the run log. Tests check all of this | Airflow itself has them all, because it hands them out. `spark-job` and `dbt-job`, started by hand, still get everything except the admin passwords |
| Logins | One per service, see part 3 | MinIO has one login for everybody, with all rights. The catalog has none: every container in the network can change the list of tables. Airflow has one user, `admin`, and a login that is meant for development (decision 27a) |
| Sensitive fields | Nothing special. Pregnancy, disability, citizenship, medicines and chosen doctors are copied because the original schema is kept complete. No report uses them | They are readable in the files, bronze, silver and gold. A real installation should leave them out at capture |
| Personal numbers | Capture replaces social security numbers and the tax numbers of employers with a keyed code (HMAC-SHA256) in memory, before anything is stored (decision 12). The owner of a small company may use their own social security number as its tax number. In a new column that nobody has looked at yet, whatever looks like such a number becomes a code, too | Names, birth dates, addresses and email addresses stay readable in bronze, silver and gold. So does a personal number in a new column of numbers whose name says nothing, or in an unusual form: the daily check only reports that column |
| Reports | First and last name and email are shortened to the first letter | Anybody who may use Trino can read gold |
| Dashboards | Grafana only sees the run log and totals. No page shows a person | |
| Docker | Airflow has no access to Docker itself, only to a proxy that blocks volumes, secrets and commands inside containers. Only the scheduler can reach that proxy | Whoever can create containers can also create one that reads the laptop's disk. So who controls the scheduler controls the laptop |
| Ports | Bound to `127.0.0.1`: nobody else on your network can reach them | On this computer, Trino, Prometheus and the mailbox ask for no password |

On a server, start with the right-hand column. [aws-and-vm.md](aws-and-vm.md#one-server) says what to replace and what to add.

## 9. When something fails

The idea behind all of it: **stop, keep what was good, say so, and continue from the same place.** A job commits everything or nothing. How far it got is written down after the commit, so in the
worst case it does the same work twice, and the second time changes nothing.

| What fails | What happens by itself | What people notice |
|---|---|---|
| A job stops halfway | Two more tries. The table is as it was. The next run does the rest | Nothing, or data that is an hour older |
| Capture stops | Docker starts it again. Postgres keeps the changes until capture has them | Alert after about 8 minutes. Nothing is lost |
| Capture stays away until 5 GB of changes are waiting | Postgres throws them away, and capture refuses to continue | An alert, and a gap in the history. `.\run.cmd resync` repairs the current data |
| Capture's bookmark in Postgres is gone | Capture waits, and gives no sign of life on purpose | Alert after about 8 minutes. `.\run.cmd resync` |
| A resync stops halfway | Its bookmark is removed, and capture doesn't start from half a copy | The same alert. Run the resync again |
| The HR database is moved, or restored from a backup | Capture sees that it is another server, or an earlier moment, and reads nothing (decision 9) | The same alert. `.\run.cmd resync` puts everything new behind everything old. Always do that after a restore, also [without an alert](decisions.md#known-limits). Only `.\run.cmd restore`, which puts back the whole platform, does it by itself |
| Somebody uses `TRUNCATE` in the HR database | It is recorded as refused | The daily comparison fails. `.\run.cmd resync` repairs it. See the [runbook](runbook.md#source_vs_gold) |
| A column in the HR database gets a type in which something would get lost | The run stops at bronze, for all tables. Nothing is rounded | HR data gets old, until somebody [decides](runbook.md#a-column-in-the-hr-database-changed) |
| A column in the HR database gets another name, or is removed | A new name arrives as a new column. The old column stays, and becomes empty for every record that changes | Alert: the daily check `known_columns` names the table. After a new name, the daily comparison fails, too. See the [runbook](runbook.md#a-column-in-the-hr-database-changed) |
| The history breaks a rule | The run stops before gold | Gold stays as it was, until it is repaired |
| A vendor delivery isn't complete, has an unknown column, or much less than the one before | The whole delivery is refused before anything of it is stored | Plans and prices stay as they were. An email every night, until somebody decides. See the [runbook](runbook.md#a-vendor-delivery-is-bad) |
| After cleaning, more than 30% of the plans are gone, or a plan has no price | The run stops before the first gold table | The same. See the [runbook](runbook.md#plan_counts) |
| A job stops between two of the plan tables in gold | Two more tries. The catalogue comes last, so no plan is on sale without a cost, and a plan without a price isn't recommended | Usually nothing. Until the next try works, a cost can be newer than its price |
| The list for the application is much too short | Nothing is published | The application keeps the lists it has |
| A check on a report fails | Nothing is published. Reports and dashboards keep their content from before | The wrong rows are only in `reports_build`, where you can look at them |
| The scheduler stops | Docker starts it again, unless somebody stopped or killed it by hand. A job that was busy runs on without it. The next job removes that one, and its step is done again, up to about 5 minutes after the restart. Missed runs are made up for with one run | Alert after 5 to 6 minutes |
| The laptop sleeps | Everything pauses, and continues afterwards | Data that is as old as the pause |

For each of the thirteen alerts, and for what else can go wrong: [runbook.md](runbook.md).
