"""What the unit's retrieve hook logged about its per-prompt session-context fetch.

The hook appends one metadata row per prompt to ``evermatter-retrieve-nudge.log`` in its hook home:
``<time> nudge fired | lane=<lane> hits=<n> session=<outcome>``. The lane and outcome are the hook's own
protocol tokens (``ready`` and ``unchanged`` mean a context packet came back), so this reads the row the hook
writes for exactly this purpose and never the prompt or the context, which the row does not hold.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

LOG_NAME = "evermatter-retrieve-nudge.log"
#: The session outcomes of the hook that mean the service answered with a context packet. A hook script cannot be
#: imported here without running its module, so `test_the_log_reader_reads_the_rows_the_real_hook_writes` pins
#: these and `_ROW` to the hook's `_SESSION_*` tokens and its `_log` row.
ANSWERED = ("ready", "unchanged")
_ROW = re.compile(r"lane=(?P<lane>\S+) hits=\d+(?: session=(?P<session>\S+))?")


def retrieve_fetches(hook_home: Path) -> dict:
    """The fetch rows of one hook home: ``rows``, ``lanes``, ``sessions`` and whether any fetch ``succeeded``.

    ``succeeded`` is true when at least one row's outcome says a packet came back; false when the hook ran and
    none did, with the counts saying why (no lane, a timeout, an abstention). A hook that logged nothing has
    ``rows`` 0 and ``succeeded`` None: unknown, not a failed fetch.
    """
    path = hook_home / LOG_NAME
    rows = [match for line in path.read_text(encoding="utf-8").splitlines() if (match := _ROW.search(line))] if path.is_file() else []
    sessions = Counter(row["session"] or "none-logged" for row in rows)
    return {
        "rows": len(rows),
        "lanes": dict(Counter(row["lane"] for row in rows)),
        "sessions": dict(sessions),
        "succeeded": any(sessions[outcome] for outcome in ANSWERED) if rows else None,
    }
