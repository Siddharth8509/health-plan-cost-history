"""One-way codes for values that must never enter the lake in readable form."""

from __future__ import annotations

import hashlib
import hmac
import re


def pii_code(value: str | None, key: bytes) -> str | None:
    """The same number always gives the same code, but the code can't be turned back without the key.

    A plain hash would not be enough: there are only a billion social security numbers, so anyone could
    hash them all and compare. The secret key prevents that.
    """
    # "Applied for" or "N/A" is no number. One code for all of them would make strangers look like one person.
    digits = re.sub(r"\D", "", value or "")
    if not digits:
        return None
    return hmac.new(key, digits.encode(), hashlib.sha256).hexdigest()
