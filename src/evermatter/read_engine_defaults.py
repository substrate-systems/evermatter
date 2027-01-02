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
from pathlib import Path

log = logging.getLogger(__name__)

#: What the engine and the door may hold, with the worker beside them, needs at least this much memory.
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
    """The memory that this service may use, in bytes: this computer's, or a lower limit on it. 0 when the computer does not say."""
    try:
        computer = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        return 0
    return min([computer, *_limits()])


def _limits() -> list[int]:
    """The memory limits on this process's control group (v2) and on each group above it. One that cannot be read is none."""
    from . import runtime_resources

    try:
        lines = runtime_resources._PROC_CGROUP.read_text(encoding="ascii").splitlines()
    except (OSError, ValueError):
        return []
    found: list[int] = []
    for path in (line.removeprefix("0::") for line in lines if line.startswith("0::")):
        group = Path(path.lstrip("/"))
        for level in (group, *group.parents):
            for name in ("memory.max", "memory.high"):
                try:
                    found.append(int((runtime_resources._CGROUP_ROOT / level / name).read_text(encoding="ascii")))
                except (OSError, ValueError):  # ValueError also for `max`, which is no limit
                    continue
    return found


def apply(environ: MutableMapping[str, str] | None = None) -> bool:
    """Switch the engine on for this service, unless its owner decided, it is a cloud service, or its memory is small."""
    from . import cloud_cell

    found = os.environ if environ is None else environ
    if (any(name in found for name in DEFAULTS) or not sys.platform.startswith("linux") or _memory() < LEAST_MEMORY_BYTES
            or cloud_cell.hosted_mode_enabled() or cloud_cell.cloud_mode_enabled()):
        return False
    found.update(DEFAULTS)
    log.info("event=read_engine_default commands=read_memory,record_memory")
    return True
