"""Which values of the HR application are personal numbers, and are stored as a code only.

Capture, a resync, the history loader and the daily comparison all ask here, so they can't disagree.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from src.sources.hr.tables import PII_COLUMNS, known_columns
from src.utils.hashing import pii_code

Coder = Callable[[Any, bytes], str | None]

# A name such as spouse_ssn, spousessn, itin, social_security_no or tax_id_2. Not tax_id_type: that only describes one.
# Nor businessname, which has "ssn" in the middle.
NAMED_SO = re.compile(
    r"(?!.*_(?:type|status|source|count|amount|income|wages)$)(?:.*ssns?\d*(?:_|$)|(?:.*_)?"
    r"(?:(?:[aip]?tin|f?ein)s?\d*(?:_|$)|ss_?(?:no|num|number)s?\d*(?:_|$)|soc(?:ial)?_?sec|employer_?identification"
    r"|(?:tax|taxpayer|national|federal)_?(?:id|ident\w*|no|num|number)s?\d*(?:_|$)))"
)
# Nine digits inside an ID or a checksum mean nothing, so those are left out before we look
IDS = re.compile(
    r"(?<![0-9a-z])(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{16,})(?![0-9a-z])", re.IGNORECASE
)
DASH = r"\s?[-\u2010-\u2015\u2212]\s?"
GAP = r"\s?[-_./\s\u2010-\u2015\u2212]\s?"
# 666-12-3456, 98-7654321 or 666123456, wherever it stands in the text. Not 123456789.50 or 0.123456789.
LOOKS_SO = re.compile(
    rf"(?<!\d)(?:\d{{3}}{GAP}\d\d{GAP}\d{{4}}|\d\d{DASH}\d{{7}}|(?<!\d\.)\d{{9}}(?!\.\d))(?!\d)"
)
# No such number fits in these types: yes or no, moments, and amounts with cents
OTHER_TYPES = re.compile(r"boolean|date|time|interval|double|real|numeric\(\d+,\s*[1-9]")
NUMBERS = re.compile(r"bigint|integer|smallint|numeric")


def coder(table: str, column: str, pg_type: str) -> Coder | None:
    """What turns a value of this column into the text to store. None if the column has no personal numbers.

    A column that nobody has looked at yet is judged by its name and by each of its values. One value too many as a
    code is put right by a resync. A readable number in the lake can't be taken back.
    """
    if column in PII_COLUMNS:
        return lambda value, key: pii_code(str(value), key)
    if OTHER_TYPES.match(pg_type):
        return None
    if NAMED_SO.match(re.sub(r"(?<=[a-z\d])(?=[A-Z])", "_", column).lower()):
        return lambda value, key: pii_code(str(value), key) or str(value)
    # In a column of numbers, nine digits can just as well be an amount or a customer. The daily check tells of it.
    if column in known_columns(table) or NUMBERS.match(pg_type):
        return None
    return lambda value, key: pii_code(value, key) if LOOKS_SO.search(IDS.sub("", value)) else value
