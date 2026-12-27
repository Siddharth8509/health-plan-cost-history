"""scripts/check.sh, which decides whether a commit is good. Here all the programs it starts are pretended."""

import os
import subprocess
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[3] / "scripts/check.sh"


def run_check(folder: Path, python: str) -> subprocess.CompletedProcess[str]:
    """Runs check.sh with programs that always succeed. `python` is what the pretended python3 does."""
    for name, body in {"ruff": "", "ty": "", "python3": python}.items():
        program = folder / name
        program.write_text(f"#!/bin/bash\n{body}\n")
        program.chmod(0o755)
    path = f"{folder}:{os.environ['PATH']}"
    return subprocess.run(
        ["bash", str(CHECK)], env={"PATH": path}, text=True, capture_output=True, check=False
    )


def test_tests_that_ran_are_counted(tmp_path):
    result = run_check(tmp_path, 'case "$*" in *pytest*) echo "12 passed in 1.00s" ;; esac')
    assert result.returncode == 0, result.stdout
    assert "PASS  unit 12 passed" in result.stdout
    assert "PASS  spark 12 passed" in result.stdout


@pytest.mark.parametrize("said", ["", "no tests ran in 0.01s"])
def test_a_test_run_without_tests_is_no_success(tmp_path, said):
    result = run_check(tmp_path, f"echo '{said}'")
    assert result.returncode == 1
    assert "FAIL  unit" in result.stdout
    assert "FAIL  spark" in result.stdout
