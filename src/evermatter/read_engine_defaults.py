"""What a local managed service does for the read engine where its owner has set nothing.

The service then answers page reads and records queries from the engine (design D10 of
``move-the-evermatter-core-to-rust``). It decides once, when its manager starts, and sets the settings in that process, so
the worker and the door inherit the same answer. An owner who has set any of them has decided, and nothing is added.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import MutableMapping

log = logging.getLogger(__name__)

#: What the engine and the door may hold, with the worker beside them, needs a computer of at least this much memory.
LEAST_MEMORY_BYTES = 7 * 1024**3
#: The memory is for these two reads. The models and vectors of a search load only when a search asks, and need more.
#: The commands that a release ships `on` (design D10, *Whose evidence*). The door compares a sample of what it serves
#: with Python, and withdraws a command whose reply was wrong.
DEFAULTS = {
    "EVERMATTER_READ_ENGINE": "on",
    "EVERMATTER_READ_ENGINE_MEMORY_MB": "512",
    "EVERMATTER_READ_DOOR_READ_MEMORY": "on",
    "EVERMATTER_READ_DOOR_RECORD_MEMORY": "on",
}


def _memory() -> int:
    """This computer's memory in bytes, or 0 when it does not say."""
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return 0


def apply(environ: MutableMapping[str, str] | None = None) -> bool:
    """Switch the engine on for this service, unless its owner decided, it is a cloud service, or the computer is small."""
    from . import cloud_cell

    found = os.environ if environ is None else environ
    if (any(name in found for name in DEFAULTS) or not sys.platform.startswith("linux") or _memory() < LEAST_MEMORY_BYTES
            or cloud_cell.hosted_mode_enabled() or cloud_cell.cloud_mode_enabled()):
        return False
    found.update(DEFAULTS)
    log.info("event=read_engine_default commands=read_memory,record_memory")
    return True
