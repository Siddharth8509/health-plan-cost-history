"""Make a table match what it should be, for a set of keys, in one Iceberg commit.

Only rows that really differ are written. Running a job twice therefore writes nothing the second time, and
"changed rows" in the run log means exactly that.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import reduce

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F

from src.utils.spark import CATALOG, align_schema, table_exists

# v2 is pinned because Athena can't read v3 yet, and a table can't go back from v3.
TABLE_PROPERTIES = {
    "format-version": "2",
    "write.metadata.delete-after-commit.enabled": "true",
    "write.metadata.previous-versions-max": "20",
}


@dataclass(frozen=True)
class Changes:
    inserted: int = 0
    updated: int = 0
    deleted: int = 0

    @property
    def total(self) -> int:
        return self.inserted + self.updated + self.deleted


def make_layer(spark: SparkSession, table: str) -> None:
    """On a clean platform there is nothing yet, not even bronze, silver or gold. Whichever job writes first makes it,
    so that no job depends on another one having run before."""
    spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {CATALOG}.{table.split('.')[0]}")


def create_table(table: str, rows: DataFrame) -> None:
    make_layer(rows.sparkSession, table)
    writer = rows.writeTo(f"{CATALOG}.{table}").using("iceberg")
    for name, value in TABLE_PROPERTIES.items():
        writer = writer.tableProperty(name, value)
    writer.create()


def _same(left: Column, right: Column) -> Column:
    return left.eqNullSafe(right)


def sync(
    spark: SparkSession, table: str, wanted: DataFrame, keys: list[str], compare: list[str], scope: DataFrame
) -> Changes:
    """Insert, update and delete until `table` holds exactly `wanted` for every key in `scope`.

    `keys` identify a row, `compare` are the columns that decide whether it changed, and `scope` says which
    rows we are responsible for. Rows outside the scope are never touched.
    """
    if not table_exists(spark, table):
        wanted = wanted.cache()
        count = wanted.count()
        create_table(table, wanted.coalesce(1 if count < 200_000 else 4))
        wanted.unpersist()
        return Changes(inserted=count)

    align_schema(spark, table, wanted)
    columns = spark.table(f"{CATALOG}.{table}").columns
    types = {f.name: f.dataType for f in spark.table(f"{CATALOG}.{table}").schema.fields}
    present = {c.lower() for c in wanted.columns}
    wanted = wanted.select(
        *(
            F.col(f"`{c}`").cast(types[c]).alias(c)
            if c.lower() in present
            else F.lit(None).cast(types[c]).alias(c)
            for c in columns
        )
    )
    existing = (
        spark.table(f"{CATALOG}.{table}")
        .join(scope, scope.columns, "left_semi")
        .select(*keys, *(c for c in compare if c not in keys))
    )
    n, o = wanted.alias("n"), existing.alias("o")
    on = reduce(lambda a, b: a & b, (F.col(f"n.`{k}`") == F.col(f"o.`{k}`") for k in keys))
    equal = reduce(
        lambda a, b: a & b, (_same(F.col(f"n.`{c}`"), F.col(f"o.`{c}`")) for c in compare), F.lit(True)
    )
    first = keys[0]
    action = (
        F.when(F.col(f"o.`{first}`").isNull(), "I")
        .when(F.col(f"n.`{first}`").isNull(), "D")
        .when(~equal, "U")
    )
    source = (
        n.join(o, on, "full_outer")
        .select(
            action.alias("_action"),
            *(
                F.coalesce(F.col(f"n.`{c}`"), F.col(f"o.`{c}`")).alias(c)
                if c in keys
                else F.col(f"n.`{c}`").alias(c)
                for c in columns
            ),
        )
        .where("_action IS NOT NULL")
        # Not cache(): Spark 4.1 can't plan a MERGE whose source still refers to the table it writes to.
        .localCheckpoint()
    )
    found = {r["_action"]: r["count"] for r in source.groupBy("_action").count().collect()}
    changes = Changes(found.get("I", 0), found.get("U", 0), found.get("D", 0))
    if changes.total:
        view = f"changes_{table.replace('.', '_')}"
        source.createOrReplaceTempView(view)
        match = " AND ".join(f"t.`{k}` = s.`{k}`" for k in keys)
        updated = [c for c in columns if c != "_created_at"]  # when the row was made: an update keeps it
        spark.sql(
            f"""MERGE INTO {CATALOG}.{table} t USING {view} s ON {match}
                WHEN MATCHED AND s._action = 'D' THEN DELETE
                WHEN MATCHED THEN UPDATE SET {", ".join(f"t.`{c}` = s.`{c}`" for c in updated)}
                WHEN NOT MATCHED THEN INSERT ({", ".join(f"`{c}`" for c in columns)})
                     VALUES ({", ".join(f"s.`{c}`" for c in columns)})"""
        )
        spark.catalog.dropTempView(view)
    return changes


def replace_partitions(
    spark: SparkSession, table: str, rows: DataFrame, partitions: list[str], order: list[str]
) -> int:
    """Swap whole partitions for new content in one commit. For large tables that are always rebuilt per part.

    Every partition becomes one or a few sorted files, so a query for one address reads very little.
    """
    # A range on the partition and the first sort column: even tasks, and files that don't overlap.
    laid_out = rows.repartitionByRange(8, *partitions, order[0]).sortWithinPartitions(*partitions, *order)
    writer = laid_out.writeTo(f"{CATALOG}.{table}")
    if table_exists(spark, table):
        align_schema(spark, table, rows)
        writer.overwritePartitions()
    else:
        make_layer(spark, table)
        writer = writer.using("iceberg").partitionedBy(*(F.col(p) for p in partitions))
        for name, value in {**TABLE_PROPERTIES, "write.distribution-mode": "none"}.items():
            writer = writer.tableProperty(name, value)
        writer.create()
    summary = spark.sql(
        f"SELECT summary FROM {CATALOG}.{table}.snapshots ORDER BY committed_at DESC LIMIT 1"
    ).first()
    assert summary is not None
    return int(summary["summary"].get("added-records", 0))
