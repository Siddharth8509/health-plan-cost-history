"""Which type can hold the old and the new values of a column? No Spark session needed."""

import pytest
from pyspark.sql.types import (
    BooleanType,
    DateType,
    DecimalType,
    DoubleType,
    FloatType,
    IntegerType,
    LongType,
    NullType,
    StringType,
    TimestampType,
)

from src.utils.spark import type_for_both


@pytest.mark.parametrize(
    ("have", "comes", "both"),
    [
        (IntegerType(), IntegerType(), IntegerType()),
        (LongType(), IntegerType(), LongType()),
        (IntegerType(), LongType(), LongType()),
        (FloatType(), DoubleType(), DoubleType()),
        (DoubleType(), IntegerType(), DoubleType()),
        (DecimalType(12, 2), DecimalType(10, 2), DecimalType(12, 2)),
        (DecimalType(12, 2), DecimalType(14, 2), DecimalType(14, 2)),
        (DecimalType(10, 2), DecimalType(12, 1), DecimalType(13, 2)),
        (DecimalType(12, 2), IntegerType(), DecimalType(12, 2)),
        (StringType(), IntegerType(), StringType()),
        (StringType(), TimestampType(), StringType()),
        (TimestampType(), NullType(), TimestampType()),
    ],
)
def test_a_type_that_holds_everything_is_found(have, comes, both):
    assert type_for_both(have, comes) == both


@pytest.mark.parametrize(
    ("have", "comes"),
    [
        (DecimalType(12, 2), DecimalType(12, 4)),
        (DecimalType(38, 10), DecimalType(38, 2)),
        (IntegerType(), StringType()),
        (IntegerType(), DoubleType()),
        (IntegerType(), DecimalType(12, 2)),
        (DoubleType(), LongType()),
        (DoubleType(), DecimalType(12, 2)),
        (DecimalType(12, 2), DoubleType()),
        (BooleanType(), IntegerType()),
        (TimestampType(), StringType()),
        (DateType(), TimestampType()),
    ],
)
def test_where_digits_or_text_would_get_lost_there_is_none(have, comes):
    assert type_for_both(have, comes) is None
