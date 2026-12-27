"""A job that refuses the data ends with a number of its own, so that Airflow doesn't try it again."""

from __future__ import annotations

import subprocess
import sys

import pytest

from src.utils.refusal import EXIT_CODE


@pytest.mark.parametrize(
    ("ending", "code"),
    [("raise RefusedError('files missing')", EXIT_CODE), ("raise RuntimeError('no memory')", 1), ("pass", 0)],
    ids=["refused", "failed", "fine"],
)
def test_the_exit_code_says_whether_a_second_try_makes_sense(ending: str, code: int) -> None:
    job = f"from src.utils.refusal import RefusedError, start\ndef main():\n    {ending}\nstart(main)"
    ended = subprocess.run([sys.executable, "-c", job], capture_output=True, text=True, check=False)
    assert ended.returncode == code
    assert ("files missing" in ended.stderr) == (code == EXIT_CODE), "the log says why"
