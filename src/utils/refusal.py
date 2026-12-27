"""A job that says no: the data is wrong, and the same job on the same data says the same again.

Airflow can't see an error in another container, only the number it ended with. So a refusal has a number of its own,
and src/dags/helpers/jobs.py doesn't try such a job a second time.
"""

from __future__ import annotations

import sys
import traceback
from collections.abc import Callable

EXIT_CODE = 65  # what Unix calls "the input data was incorrect"


class RefusedError(RuntimeError):
    """Not for a database that doesn't answer or a full disk: a second try can solve those."""


def start(job: Callable[[], None]) -> None:
    try:
        job()
    except RefusedError:
        traceback.print_exc()
        sys.exit(EXIT_CODE)
