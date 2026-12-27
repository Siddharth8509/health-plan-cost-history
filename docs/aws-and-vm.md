# From a laptop to a server or to AWS

This project runs completely on one laptop, in Docker Desktop. Nothing in it needs the cloud. This page says what each part would
become somewhere else, what you would have to change, and when that is worth it.

**Tested:** the laptop version, all of it. **Not tested:** everything below about servers and AWS. It is a map for a migration, not a report of
one. What it says about other products comes from their own documentation, read on 27 December 2026; the links are next to it.

## Why it moves easily

1. **A job is a container.** It gets its settings from the environment, does one thing, writes to the run log and stops. Airflow, a
   Kubernetes pod or a cloud scheduler can start it the same way.
2. **A job never asks where it runs.** `src/utils/settings.py` is the only place that reads addresses and passwords.
3. **Storage speaks S3.** MinIO and S3 use the same protocol, so the jobs read and write in the same way.
4. **Tables are Iceberg.** Spark, Trino, Athena, Snowflake and others read them. The data isn't locked into one product.
5. **Change files have the shape of those of AWS DMS:** an `Op` column, a full copy first, then files in folders per day. The shape, not every detail.
   DMS needs an [adapter](#aws-dms-instead-of-our-capture-service) in between.

## Three places to run it

| | Laptop (this project) | One server (VM) | AWS services |
|---|---|---|---|
| Good for | learning, development, demonstrations | one team, up to some hundreds of GB | many teams, growing data, strict availability |
| Who repairs it at night | nobody has to | you | mostly AWS |
| Cost | none | one fixed monthly price | per use, plus services that always run |
| Effort to set up | one command | some days, because a few parts have to be replaced first | weeks |

**Most companies of moderate size do well with the middle column.** A single server with Docker Compose runs this project after the changes in the
next part. AWS services become interesting when several jobs have to run at the same time, when data no longer fits one machine, or when nobody
should have to care for servers.

## One server

What stays: everything in this repository, including `docker-compose.yml`, except the parts below.

**Replace first. These parts are fine on a laptop, and not meant for more:**

| Part | Why not | Use instead |
|---|---|---|
| The list of tables: `apache/iceberg-rest-fixture` | It is what the Iceberg project uses for its own tests. The word *fixture* means that, and it is described as a [test fixture](https://hub.docker.com/r/apache/iceberg-rest-fixture). It has no login: whoever reaches it can change every table | A catalog that is made for daily use, such as [Apache Polaris](https://polaris.apache.org/). On AWS: the Glue Data Catalog. The tables stay where they are; each one is [registered](https://iceberg.apache.org/docs/latest/spark-procedures/#register_table) once in the new catalog |
| The login of Airflow: *Simple Auth Manager* | "Intended for development and testing only", and "production deployments must use a production-grade auth manager", says [Airflow](https://airflow.apache.org/docs/apache-airflow/stable/security/security_model.html). We have one user, `admin`, with a password in a file | The auth manager of [FAB](https://airflow.apache.org/docs/apache-airflow-providers-fab/stable/auth-manager/index.html), with users, roles and single sign-on, or [Keycloak's or that of AWS](https://airflow.apache.org/docs/apache-airflow-providers/core-extensions/auth-managers.html). Choose before people start to use it: Airflow calls a later switch "[a heavy operation](https://airflow.apache.org/docs/apache-airflow/stable/core-concepts/auth-manager/index.html)" |
| Trino without a login | A new Trino has [no security switched on](https://trino.io/docs/current/security/overview.html). Whoever reaches it can read and change every table | HTTPS, a login, and rules for who may read what. That page gives the order |
| MinIO from an archive | Nobody repairs this build any more ([decision 27](decisions.md#27-object-storage-from-an-archive)) | S3, or another S3-compatible server that is maintained |

**Then take care of:**

| Subject | What to do |
|---|---|
| Size | 8 cores, 32 GB of memory and 200 GB of SSD is a comfortable start. Leave the `spark` pool in Airflow at one slot: with a second one, jobs would stop each other. Two at a time need a change in the code first ([decision 26](decisions.md#26-one-spark-job-at-a-time)) |
| Access | Ports are bound to `127.0.0.1` on purpose. Put a reverse proxy with HTTPS and single sign-on in front; don't open the ports. Prometheus and the mailbox have no login of their own |
| Passwords | Move them from `.env` to a secret store, or at least to files only root can read |
| Private data | Leave out at capture what nobody uses. See [Privacy](../README.md#limits) in the README |
| Backups | There are commands, made for Windows: `run.cmd backup` and `run.cmd restore`. A server needs three things more: a schedule for every night, a copy on **another** machine, and somebody who practises putting one back. Keep `.env` apart from the copies |
| Source database | It is somebody else's in real life. Ask its owner for logical replication, a login with `REPLICATION`, and a limit for unread log |
| Alerts | Change the mail address in `monitoring/grafana/provisioning/alerting/` to a real one |
| Deployment | Let the CI build images with a version number, and let the server pull them. Don't build on the server |

The next step up is Kubernetes: the same images, with `KubernetesPodOperator` instead of `DockerOperator` in `src/dags/helpers/jobs.py`. That
is one function. The result that a job hands back needs care there too: see Airflow in the next table.

## AWS, part by part

**The smallest move changes only where things are stored:** files to S3, the list of tables to Glue, the databases to Aurora or RDS. Capture, Spark, Trino,
dbt, Airflow and Grafana stay containers on one EC2 server. The AWS services for those can follow one at a time, and each is a project of its own.

| Here | On AWS | What changes in this repository |
|---|---|---|
| Postgres (HR application) | Aurora PostgreSQL or RDS | Set `rds.logical_replication` to 1 and [restart the database](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/AuroraPostgreSQL.Replication.Logical.Configure.html). The login for capture gets the role [`rds_replication`](https://docs.aws.amazon.com/dms/latest/userguide/CHAP_Source.PostgreSQL.html) instead of `REPLICATION`. The change log starts to count again: see [below](#another-database-server-counts-from-the-start) |
| `capture/service.py` | The same container on ECS or EC2, **or** AWS DMS | The same container: its address. Aurora PostgreSQL 16 has the plugin it needs, [`wal2json`](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraPostgreSQLReleaseNotes/AuroraPostgreSQL.Extensions.html). DMS: a small [adapter](#aws-dms-instead-of-our-capture-service) has to be written |
| MinIO | S3 | Settings, and moving the tables: see [below](#s3-instead-of-minio) |
| Iceberg REST catalog on Postgres | Glue Data Catalog | Spark: `type=glue` and the path of the warehouse in `spark-defaults.conf` ([Iceberg](https://iceberg.apache.org/docs/latest/aws/#glue-catalog)). Trino: `iceberg.catalog.type=glue` in `config/trino/catalog/lakehouse.properties` ([Trino](https://trino.io/docs/current/object-storage/metastores.html)). Leave out `CATALOG_URI`, nothing asks for it then. Glue also has an [Iceberg REST address](https://docs.aws.amazon.com/glue/latest/dg/connect-glu-iceberg-rest.html), but the list of what it can do has no views, and dbt makes views here |
| Spark container | EMR Serverless, or Glue jobs | How a job is started, see Airflow. The versions fit: this project has Spark 4.1.4 and Iceberg 1.11.0, [EMR Spark 8.2.0](https://docs.aws.amazon.com/emr/latest/ReleaseGuide/emr-spark820-release.html) has 4.1.3 and 1.11.0, [Glue 6.1](https://docs.aws.amazon.com/glue/latest/dg/release-notes.html) has Spark 4.1.3. Our image can't be used as it is: for EMR Serverless it must be [built on theirs](https://docs.aws.amazon.com/emr/latest/EMR-Serverless-UserGuide/application-custom-image.html). Run the tests on the version you get |
| Trino | The same container, or Athena | The same container: nothing more than above. Athena: more than the address, see [below](#athena-instead-of-trino) |
| dbt with `dbt-trino` | Stays with Trino. With Athena: `dbt-athena` | With Athena, see [below](#athena-instead-of-trino) |
| Airflow in containers | Airflow on EC2, or MWAA | MWAA has [our version, 3.3.1](https://docs.aws.amazon.com/mwaa/latest/userguide/airflow-versions.html), and people log in [through AWS](https://docs.aws.amazon.com/mwaa/latest/userguide/access-policies.html). It takes [no images of your own](https://docs.aws.amazon.com/mwaa/latest/userguide/mwaa-faqs.html#custom-image), and there is no Docker of ours for the `DockerOperator` to talk to. So `src/dags/helpers/jobs.py` is written again, with [EMR Serverless](https://airflow.apache.org/docs/apache-airflow-providers-amazon/stable/operators/emr/emr_serverless.html) for Spark and [ECS](https://docs.aws.amazon.com/mwaa/latest/userguide/samples-ecs-operator.html) for dbt. The DAG files stay. One thing gets lost on the way: a job says how much it changed in the last line of its log, and `DockerOperator` hands that to Airflow. Until the new helper does the same, every run counts as a change, and the reports are built every hour |
| Postgres (run log, catalog) | a small RDS database | Its address |
| Prometheus and Grafana | The same containers, or CloudWatch with Amazon Managed Grafana | Managed Grafana has [version 13, up to 13.2](https://docs.aws.amazon.com/grafana/latest/userguide/version-differences.html); the dashboards are made for 13.4. The pages that read Postgres need only the new address. The page System needs CloudWatch queries. You get a workspace and not an image, so our style sheet can't come along, and the pages get Grafana's normal look. The panel plugin has to come from [its catalog](https://docs.aws.amazon.com/grafana/latest/userguide/grafana-plugins.html) |
| `.env` | Secrets Manager and Parameter Store | Whoever starts a job passes the values in |
| Docker images on the laptop | ECR | The push step in the CI |
| Docker network | VPC with private subnets and security groups | New: Terraform for all of the above |

### S3 instead of MinIO

**The jobs.** Leave out `S3_ENDPOINT`, `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` (here they stand at the top of `docker-compose.yml`). Without an address the jobs go to S3, and without keys they use the role of the
machine or container they run on. The libraries look for it themselves: [boto3](https://docs.aws.amazon.com/boto3/latest/guide/credentials.html) for Python,
[S3A](https://hadoop.apache.org/docs/stable/hadoop-aws/tools/hadoop-aws/index.html) for the files Spark reads. One key without the other is an error. Set `S3_REGION`.

**The settings files.** Spark needs no change for this: what is special about MinIO is only set when there is an `S3_ENDPOINT` (`src/utils/spark.py`). Trino has a file that is written for MinIO,
`config/trino/catalog/lakehouse.properties`. Take out `s3.endpoint`, `s3.path-style-access` and the two keys. [Trino](https://trino.io/docs/current/object-storage/file-system-s3.html) then uses the
role as well.

**The names.** A bucket name must be [unique across all AWS accounts](https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucketnamingrules.html), so `landing` and `lakehouse` will be taken. The first has a setting,
`LANDING_BUCKET`. The second is part of the warehouse path.

**The tables. Copying the bucket isn't enough.** Iceberg writes the full address of every file into its own lists, with the name of the bucket. There are two ways:

| Way | How | Good to know |
|---|---|---|
| Move the tables | [`rewrite_table_path`](https://iceberg.apache.org/docs/latest/spark-procedures/#rewrite_table_path) writes the lists again with the new address. Then copy the files and register each table | Keeps everything, also old versions |
| Build them again | Copy only the landing files, and run the pipelines from the start | A normal run can't bring back two tables, so move those: `reports_history.snp_medical_plans` (what the plans looked like earlier) and `gold.plan_recommendations` (lists that people have decided on) |

Also add encryption with your own key (KMS), and rules for old files. **Never let a rule delete landing files:** they are the only complete source of the history.

### Another database server counts from the start

The order of all changes is their position in the log of the database ([decision 9](decisions.md#9-order-by-log-position-not-by-time)). Such a position means something on one server only. Whoever moves the HR
database gets new ones. AWS says it about the way from RDS to Aurora: "[an entirely new LSN value](https://aws.amazon.com/blogs/database/migrating-amazon-rds-for-postgresql-to-amazon-aurora-using-seeded-logical-replication/)", where LSN is the position. From one Aurora to
another by snapshot they go on, says the same page.

If the new positions are lower, tomorrow's changes sort before yesterday's, and the history is wrong without any error. So the platform remembers which server it reads. When that is another one, or its log is
shorter than what we have read, capture refuses to go on and asks for `run.cmd resync`. Every resync starts a new **generation**, and the generation stands at the front of the change number. So everything new comes
after everything old, whatever the positions are. The steps are in [src/sources/hr/README.md](../src/sources/hr/README.md#after-a-restore-or-a-move-of-the-hr-database).

A resync knows only the end result. So plan the move like this: stop the application, wait until capture has read everything, move the database, resync, start the application.

### AWS DMS instead of our capture service

DMS is AWS's own service that reads a database log and writes files to S3. It saves you from caring for a service that always runs. **It is not a drop-in replacement.** The names and columns look
alike, but these differences matter:

| | Our capture | AWS DMS |
|---|---|---|
| Names of a full copy | One file per copy. `LOAD00000002` is a second copy, made by a resync | [Counts in hexadecimal](https://docs.aws.amazon.com/dms/latest/userguide/CHAP_Target.S3.html): after `LOAD00000009` comes `LOAD0000000A`. A big table gets several files for **one** copy; without another setting, a file ends at 1 GB |
| `Op` in a full copy | `I` | Not there, unless you set [`IncludeOpForFullLoad`](https://docs.aws.amazon.com/dms/latest/userguide/CHAP_Target.S3.html). That page promises it for Parquet in one place, and speaks only of CSV in another. Try it |
| Change number and log position in a full copy | Filled | [An empty text](https://docs.aws.amazon.com/dms/latest/userguide/CHAP_Tasks.CustomizingTasks.TableMapping.SelectionTransformation.Expressions.html) |
| Change number of a change | 30 digits, starting with the generation and the log position | 35 digits, starting with a time |
| Time of a change | A timestamp in UTC | A text, `yyyy-MM-dd HH:mm:ss.SSSSSS` |
| Empty table | A file without rows, that says when it was read | No file at all |
| The key of a record changes | A delete and an insert | [Ignored](https://docs.aws.amazon.com/dms/latest/userguide/CHAP_Source.PostgreSQL.html) |
| `TRUNCATE` in the source | Reported as refused. No file is touched | **Deletes all files of the table from the bucket**, unless you [switch that off](https://docs.aws.amazon.com/dms/latest/userguide/CHAP_Tasks.CustomizingTasks.TaskSettings.DDLHandling.html) |
| Personal numbers | A code made with a secret key, before anything is stored | [Masking](https://docs.aws.amazon.com/dms/latest/userguide/CHAP_Tasks.CustomizingTasks.TableMapping.SelectionTransformation.Masking.html) without a secret. There are fewer than a billion social security numbers, so a computer tries them all in minutes and knows which code belongs to which number |

**What our bronze job would do with such files today:** refuse them, because the time is a text and our tables have a timestamp. Solve only that, and it gets worse. It takes `LOAD00000002` for a newer copy, and marks every
record that is only in `LOAD00000001` as deleted, without an error. Only a table with ten files or more stops it: it doesn't know the name `LOAD0000000A`, and then loads nothing at all.

**So a move needs an adapter:** one small job between the bucket of DMS and our folder `landing`. It reads the files of DMS and writes files in our layout, with the functions of
`src/sources/hr/capture/files.py`. Everything after it stays as it is. It must:

1. wait until DMS says that the full copy of a table is complete, and put all its `LOAD` files together into **one** copy;
2. read the numbers in the names as hexadecimal;
3. fill in `Op = 'I'` for the rows of a full copy, if DMS doesn't;
4. give the rows of a full copy a log position and a change number: after everything older, before the first change that follows;
5. turn the log position and the order of DMS into our change number, in the right generation;
6. turn the text of the time into a timestamp in UTC;
7. write a file for a table that is empty, because DMS writes none;
8. drop changes that come twice. DMS says that this can happen.

**A new full copy on top of the history we have** needs one thing more. DMS calls its first file `LOAD00000001` again. To our job that is the very first copy, before which there was nothing. So a record that was
deleted between the last change of the old way and the copy of DMS would stay alive for ever. The adapter has to give the copy the next free number and a new generation, as `capture/resync.py` does. Then bronze adds the
missing deletes.

**DMS needs these settings:** `DataFormat=parquet`, `DatePartitionEnabled=true`, `TimestampColumnName`, `IncludeOpForFullLoad=true`, two extra columns for `$AR_H_CHANGE_SEQ` and `$AR_H_STREAM_POSITION`, nothing done for
`TRUNCATE` and `DROP`, the plugin `test_decoding` (complete old rows don't work with its other one, `pglogical`), and a heartbeat, so that a quiet database doesn't keep its log.

**Two things DMS can't do at all.** It can't make our code for personal numbers: leave those columns out, or let the adapter replace them, and accept that they are readable in the bucket of DMS until then. Decide this with
whoever is responsible for privacy. And it doesn't write into our run log how far it has read. The daily comparison (`job_compare_source.py`) waits for that number, so it needs another source for it.

### Athena instead of Trino

Athena is made from [Trino and Presto](https://docs.aws.amazon.com/athena/latest/ug/engine-versions-reference-0003.html), so most queries work as they are. Around the queries, more changes than the address:

| Subject | Here | With Athena |
|---|---|---|
| Connection | The Trino driver, in `src/utils/dbt_runner.py` and in dbt | Athena has [drivers of its own](https://docs.aws.amazon.com/athena/latest/ug/athena-bi-tools-jdbc-odbc.html), and an API. The Trino driver can't talk to it |
| Publishing a report | `dbt_runner.publish` uses `CREATE OR REPLACE TABLE ... AS`: one step, and a reader never finds a missing table ([Trino](https://trino.io/docs/current/connector/iceberg.html)) | [`CREATE TABLE AS`](https://docs.aws.amazon.com/athena/latest/ug/create-table-as.html) has no `OR REPLACE`. So `publish` has to be written again. See below |
| How dbt replaces a table | `on_table_exists: replace` in `dbt_project.yml` | [`dbt-athena`](https://docs.getdbt.com/reference/resource-configs/athena-configs) builds the new table next to the old one. Then it [gives both another name](https://github.com/dbt-labs/dbt-adapters/blob/main/dbt-athena/src/dbt/include/athena/macros/materializations/models/table/table.sql), in two steps. Between the two, the table isn't there for a moment |
| Times | To the microsecond, with a time zone, in all layers | [To the millisecond only](https://docs.aws.amazon.com/athena/latest/ug/querying-iceberg.html), for reading and for writing. And it can [create only columns without a time zone](https://docs.aws.amazon.com/athena/latest/ug/querying-iceberg-supported-data-types.html). So every model with a time needs a conversion, and two versions of a record within one millisecond look like the same moment |
| dbt settings | `profiles.yml`, `macros/trino_overrides.sql`, the settings of tables | All three written again, with `table_type: iceberg` and a place for the files. Snapshots work, also with deleted rows |
| Run log | The reports read it as `platform.ops.*` | Trino's connectors [don't exist in Athena](https://docs.aws.amazon.com/athena/latest/ug/other-notable-limitations.html). It needs a *federated query* connector, or a copy of the run log in the lake |
| List of tables | Any Iceberg catalog | [Only Glue, and only Iceberg version 2](https://docs.aws.amazon.com/athena/latest/ug/querying-iceberg.html). That is why our tables are pinned to version 2 |

**How to publish with Athena.** Give every build a schema of its own, for example `reports_build_0412`. Test it there. Then point a view at it: [`CREATE OR REPLACE VIEW`](https://docs.aws.amazon.com/athena/latest/ug/create-view.html)
`reports.mrt_... AS SELECT * FROM reports_build_0412.mrt_...`. A view is replaced in one statement, and the reader never sees a report that hasn't passed. Remove old schemas after some days. The copy of the totals to
Postgres stays, with another driver.

**Our advice: keep Trino at first.** One container with a role reads Glue and S3, and nothing in dbt should have to change. Athena saves you from caring for that container. It is a good step later, on its own.

## A good order for a move to AWS

1. **Storage and catalog**, S3 and Glue. Run the existing containers against them from the laptop. If that works, the rest is about how jobs start.
2. **Jobs**, on EMR Serverless or ECS, still started by the local Airflow.
3. **Capture**, only if you want DMS. First write the adapter. Then let DMS run next to our own service for two weeks, with **its own bucket and its own bronze, silver and gold tables**. In the same
   tables every change would arrive twice under two numbers. Compare both golds with each other and with the HR database every day.
4. **Airflow and the reports.** Only then switch the laptop off.
5. **Athena**, if you still want it.

At each step the old and the new way run side by side, and a check compares them. No step needs a big bang.

## What costs money on AWS

There are no amounts here, because they depend on region and use, and change. These parts run all the time, whether there is work or not, and usually
decide the bill of a small platform: the Airflow environment, the DMS instance, the databases and NAT gateways. Storage and Spark jobs are
usually the small part at this size. Use the AWS pricing calculator with your own numbers before deciding.
