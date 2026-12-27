"""Files with numbers for a calculation, such as assumptions.csv. When somebody changes one, everything that was made with
it has to be made again. Without this, a new number would only count from the next delivery on."""

from __future__ import annotations

import hashlib
from pathlib import Path

from src.utils.run_log import get_state, set_state


def _checksum(file: Path) -> str:
    return hashlib.sha256(file.read_bytes()).hexdigest()


def has_changed(name: str, file: Path) -> bool:
    """Also true when nobody has written it down yet: then we don't know what the table was made with."""
    return get_state(name) != _checksum(file)


def remember(name: str, file: Path) -> None:
    """Call it after the table is written. After a crash before that, the next run calculates once more."""
    set_state(name, _checksum(file))
