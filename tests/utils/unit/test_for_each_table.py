"""One table that fails must not keep the others from their turn, and nobody may miss that it failed."""

from __future__ import annotations

import pytest

from src.utils.refusal import RefusedError
from src.utils.spark import for_each_table


def test_what_changed_is_added_up() -> None:
    assert for_each_table(["a", "bb", "ccc"], len) == 6
    assert for_each_table([], len) == 0


def test_every_table_gets_its_turn_and_all_failures_are_named() -> None:
    done = []

    def work(table: str) -> int:
        if table in ("a", "c"):
            raise ValueError(f"{table} is broken")
        done.append(table)
        return 1

    with pytest.raises(RuntimeError, match=r"^2 table\(s\) failed: a, c$") as failed:
        for_each_table(["c", "b", "a", "d"], work, parallel=1)
    assert done == ["b", "d"]
    assert str(failed.value.__cause__) == "c is broken", "the log shows the first one in full"
    assert not isinstance(failed.value, RefusedError)


@pytest.mark.parametrize(("other", "refused"), [(None, True), (OSError("disk full"), False)])
def test_it_is_a_refusal_only_if_a_second_try_helps_no_table(other: Exception | None, refused: bool) -> None:
    errors = {"a": RefusedError("would lose cents"), "b": other}

    def work(table: str) -> int:
        if error := errors[table]:
            raise error
        return 1

    with pytest.raises(RuntimeError, match="failed: a") as failed:
        for_each_table(errors, work)
    assert isinstance(failed.value, RefusedError) == refused
