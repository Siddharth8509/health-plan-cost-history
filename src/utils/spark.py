"""One way to get a Spark session, with addresses and passwords from the job's settings."""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import (
    BooleanType,
    ByteType,
    DataType,
    DateType,
    DecimalType,
    DoubleType,
    FloatType,
    IntegerType,
    LongType,
    NullType,
    NumericType,
    ShortType,
    StringType,
    TimestampType,
)

from src.utils import settings
from src.utils.refusal import RefusedError

log = logging.getLogger(__name__)
CATALOG = "lakehouse"
# Whole numbers, and how many digits they can have.
DIGITS: dict[type[DataType], int] = {ByteType: 3, ShortType: 5, IntegerType: 10, LongType: 19}


def storage_options() -> dict[str, str]:
    """Where the tables and files are. What isn't set is left out: Spark then finds S3 and the role of the machine itself,
    while an empty address or key would win from them."""
    s, catalog, files = settings.storage(), f"spark.sql.catalog.{CATALOG}", "spark.hadoop.fs.s3a"
    options = {f"{catalog}.client.region": s.region, f"{files}.endpoint.region": s.region}
    if uri := settings.catalog_uri():
        options[f"{catalog}.uri"] = uri
    if s.endpoint:
        options |= {f"{catalog}.s3.endpoint": s.endpoint, f"{files}.endpoint": s.endpoint}
        options |= {f"{catalog}.s3.path-style-access": "true", f"{files}.path.style.access": "true"}
    if s.access_key and s.secret_key:
        options |= {f"{files}.access.key": s.access_key, f"{files}.secret.key": s.secret_key}
    return options


def session(app_name: str) -> SparkSession:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    logging.getLogger("py4j").setLevel(logging.WARNING)
    builder = SparkSession.builder.appName(app_name)
    for name, value in storage_options().items():
        builder = builder.config(name, value)
    return builder.getOrCreate()


def run_id() -> Column:
    """The Airflow run that writes a row. Empty when a job is started by hand."""
    return F.lit(settings.airflow_run_id()).cast("string")


def table_exists(spark: SparkSession, name: str) -> bool:
    return spark.catalog.tableExists(f"{CATALOG}.{name}")


def current_snapshot(spark: SparkSession, table: str) -> int | None:
    rows = spark.sql(
        f"SELECT snapshot_id FROM {CATALOG}.{table}.snapshots ORDER BY committed_at DESC LIMIT 1"
    ).collect()
    return rows[0].snapshot_id if rows else None


def for_each_table(tables: Iterable[str], work: Callable[[str], int], parallel: int = 4) -> int:
    """Run `work` for several tables at once. All of them get their turn; failures are reported together.

    They are a refusal only if every table was refused. Otherwise a second try helps at least one of them.
    """
    failures: dict[str, BaseException] = {}
    changed = 0
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        futures = {table: pool.submit(work, table) for table in tables}
        for table, future in futures.items():
            try:
                changed += future.result()
            except Exception as error:
                log.exception("%s failed", table)
                failures[table] = error
    if failures:
        errors = list(failures.values())
        kind = RefusedError if all(isinstance(e, RefusedError) for e in errors) else RuntimeError
        raise kind(f"{len(failures)} table(s) failed: {', '.join(sorted(failures))}") from errors[0]
    return changed


def report(changed: int, **extra: object) -> None:
    """The last line a job prints. Airflow reads it to decide whether anything downstream should run."""
    print(json.dumps({"changed": changed, **extra}), flush=True)


def type_for_both(have: DataType, comes: DataType) -> DataType | None:
    """A type for the column `have` that also holds every value of `comes`. None if something would get lost.

    It is always a type that Iceberg can give an existing column: the same kind of number, only wider.
    """
    if have.simpleString() == comes.simpleString() or isinstance(comes, NullType):
        return have
    if isinstance(have, StringType):
        readable = (NumericType, BooleanType, DateType, TimestampType)
        return have if isinstance(comes, readable) else None
    had, digits = DIGITS.get(type(have), 0), DIGITS.get(type(comes), 0)
    if had and digits:
        return have if had >= digits else comes
    if isinstance(have, FloatType) and isinstance(comes, DoubleType):
        return comes
    if isinstance(have, DoubleType) and (isinstance(comes, FloatType) or 0 < digits <= 10):
        return have  # a double is exact up to 15 digits
    if isinstance(have, DecimalType) and (digits or isinstance(comes, DecimalType)):
        whole, scale = digits, 0
        if isinstance(comes, DecimalType):
            whole, scale = comes.precision - comes.scale, comes.scale
        precision = max(have.precision - have.scale, whole) + have.scale
        if scale <= have.scale and precision <= 38:
            return DecimalType(precision, have.scale)
    return None


def align_schema(spark: SparkSession, table: str, df: DataFrame) -> list[str]:
    """Make the table fit the data: add new columns and widen numbers. Returns the names that were added.

    A type that would lose something is refused. Spark would round the values without saying so.
    """
    existing = {f.name.lower(): f for f in spark.table(f"{CATALOG}.{table}").schema.fields}
    new = [f for f in df.schema.fields if f.name.lower() not in existing]
    wider, refused = [], []
    for column in df.schema.fields:
        have = existing.get(column.name.lower())
        if have is None:
            continue
        both = type_for_both(have.dataType, column.dataType)
        if both is None:
            comes, has = column.dataType.simpleString(), have.dataType.simpleString()
            refused.append(f"{column.name} comes as {comes}, but the table has {has}")
        elif both.simpleString() != have.dataType.simpleString():
            wider.append((have.name, both.simpleString()))
    if refused:
        raise RefusedError(
            f"{table}: {'; '.join(refused)}. That would lose information, so nothing was written. "
            "What to do: src/sources/hr/README.md, 'A column gets another type'."
        )
    for name, kind in wider:
        spark.sql(f"ALTER TABLE {CATALOG}.{table} ALTER COLUMN `{name}` TYPE {kind}")
        log.info("%s: column %s is now %s", table, name, kind)
    for column in new:
        spark.sql(
            f"ALTER TABLE {CATALOG}.{table} ADD COLUMN `{column.name}` {column.dataType.simpleString()}"
        )
        log.info("%s: new column %s %s", table, column.name, column.dataType.simpleString())
    return [c.name for c in new]
