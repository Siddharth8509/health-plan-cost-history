"""Does the capture service work? Docker asks this every half minute, see docker-compose.yml."""

from __future__ import annotations

import sys

from src.utils import settings
from src.utils.postgres import query


def complaint() -> str | None:
    [[seconds]] = query(
        settings.ops_db(), "SELECT extract(epoch FROM now() - max(heartbeat_at)) FROM ops.capture_status"
    )
    if seconds is not None and seconds < 45:  # it gives a sign every 15 seconds
        return None
    # Without a starting point in the log it waits, and gives no sign on purpose: there is an alert for that. Only a resync
    # makes a new one, and for that the platform has to run. So this is no reason to say that the platform didn't start.
    if not query(settings.source_db(), "SELECT 1 FROM pg_replication_slots"):
        return None
    return "Capture has a starting point, but gives no sign of life"


if __name__ == "__main__":
    sys.exit(complaint())
