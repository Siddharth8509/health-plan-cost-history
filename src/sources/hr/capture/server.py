"""Which database server our change numbers count on, and how to go on when it is another one.

A log position only means something on the server that gave it. After a restore or a move, the HR database starts with a
lower one, and its changes would look older than everything we already have. So the platform remembers the server, and
every full copy by a resync starts a new generation, which comes first in the change number (`place` in files.py).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from src.utils import settings
from src.utils.postgres import execute, query
from src.utils.run_log import get_state, set_state

CAPTURED = "captured_server"  # the name of the note in ops.platform_state


@dataclass(frozen=True)
class Server:
    system: str  # Postgres gives every server a number of its own
    timeline: int  # goes up when a backup is restored up to a moment, and when a standby takes over
    position: int  # how far its log is


def lsn_to_int(lsn: str) -> int:
    """'0/16B3748' as one number, so positions can be compared and sorted."""
    high, low = lsn.split("/")
    return (int(high, 16) << 32) + int(low, 16)


def server_of(replication: Any) -> Server:
    """Asked on the connection that also reads the changes, so the answer is about the right server."""
    with replication.cursor() as cur:
        cur.execute("IDENTIFY_SYSTEM")
        system, timeline, position, _ = cur.fetchone()
    return Server(system, timeline, lsn_to_int(position))


def _remember(server: Server, generation: int) -> int:
    note = {"generation": generation, "system": server.system, "timeline": server.timeline}
    set_state(CAPTURED, json.dumps(note))
    return generation


def generation_to_go_on(server: Server, confirmed: int) -> int:
    """The generation in which capture goes on. An error when this isn't the server of our last full copy any more.

    `confirmed` is how far we had read. A disk that was put back has the same server on it, only with a shorter log.
    """
    known = json.loads(get_state(CAPTURED) or "null")
    if known and (known["system"], known["timeline"]) != (server.system, server.timeline):
        raise RuntimeError(
            f"This is another HR database (server {server.system}, timeline {server.timeline}) than the one we followed "
            f"until now (server {known['system']}, timeline {known['timeline']}). It was moved, restored, or a standby "
            "took over. Nothing was read. Run: run.cmd resync"
        )
    if server.position < confirmed:
        raise RuntimeError(
            f"The HR database was put back to an earlier moment: its log ends at {server.position}, and we had already "
            f"read up to {confirmed}. Nothing was read. Run: run.cmd resync"
        )
    # Without a note this is the first start, or the first one since the platform makes such notes.
    return known["generation"] if known else _remember(server, 0)


def next_generation(server: Server) -> int:
    """For a new full copy. Always one higher, also on the same server: then nobody has to find out what happened."""
    known = json.loads(get_state(CAPTURED) or "null")
    return _remember(server, known["generation"] + 1 if known else 1)


def confirmed_before(slot: str) -> int:
    """How far capture had read when it last reported that it was alive."""
    rows = query(
        settings.ops_db(), "SELECT confirmed_lsn FROM ops.capture_status WHERE slot_name = %s", (slot,)
    )
    return (rows[0][0] or 0) if rows else 0


def forget_what_was_confirmed(slot: str) -> None:
    """The old number may belong to another server. The daily comparison would believe that capture is far ahead."""
    execute(
        settings.ops_db(), "UPDATE ops.capture_status SET confirmed_lsn = 0 WHERE slot_name = %s", (slot,)
    )
